#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""The road-shape record (kind 0x00fa) in the even pair of a level-1 background directory:
header, a geometry unit of twelve layer pairs, then the shapes, one per drawn link chain."""
import collections, math, os, re, struct, sys
from dataclasses import dataclass, field
from typing import Any
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg
import clarion_format

FMT = clarion_format.DEFAULT   # set by rd_build from the profile

ROAD_LABEL = 0x00ff   # type word of a road label entry; a place, water or POI name has another
STYLE = 0x101e        # the style word 79,182 of 128,000 shipped level-1 shapes carry: no limit
FERRY_STYLE = 0x001e  # measured on every class-10 shape at both levels; style_word's oneway
                      # bit would also clear bit 12, but a ferry link is two-way

def style_word(limit, oneway=False):
    """Level-1 style word for a posted limit, or the plain one for none. A one-way link
    clears the two-way bit, bit 12 on QY8 and bit 13 on QY7."""
    w = 0x1e if not limit or limit % 5 or not 5 <= limit <= 160 else 0x20 | (limit // 5 - 1)
    return w if oneway else w | FMT.twoway

def limit_of(style):
    """The posted limit a style word carries, or None."""
    return ((style & 0x1f) + 1) * 5 if style & 0x20 else None

def parse_speed(maxspeed, unit='km/h'):
    """(value, unit) for the first ';'-part of an OSM maxspeed tag ('50', '50.0', '30 mph'): an
    explicit 'mph' or 'km/h' suffix names its own unit, else it's posted in `unit`. None when it
    does not parse. Shared with rd_encode.speed_of, which wants the raw km/h instead of a signed,
    rounded limit."""
    if not maxspeed: return None
    parts = str(maxspeed).strip().lower().split(';')[0].split()
    try: v = float(parts[0])
    except (ValueError, IndexError): return None
    src = parts[1] if len(parts) > 1 and parts[1] in ('mph', 'km/h') else unit
    return v, src

def to_kmh(v, src):
    return v * 1.609344 if src == 'mph' else v

def speed_limit(maxspeed, unit='km/h'):
    """OSM maxspeed as a posted limit in `unit`, or None when it isn't a multiple of 5."""
    p = parse_speed(maxspeed, unit)
    if p is None: return None
    v, src = p
    if src != unit: v = v / 1.609344 if unit == 'mph' else v * 1.609344
    v = round(v)
    if src != unit: v = 5 * round(v / 5)
    return v if v % 5 == 0 and 5 <= v <= 160 else None

# OSM highway -> (level-1 layer, class), level-2 class, level-3 class; class follows road standard, not route prefix.
# A road carried at level 2 keeps its level-2 class at level 1: on factory B30R070R every one of the 36,326
# level-2 links steps onto a level-1 link of the same class, and classes 8 and 9 are level-1-only roads.
CLASSES = {
    'motorway':       ((7, 1), 1, 3),
    'motorway_link':  ((7, 1), 1, 3),
    'trunk':          ((6, 3), 3, 4),
    'trunk_link':     ((6, 3), 3, 4),
    'primary':        ((6, 4), 4, 5),
    'primary_link':   ((6, 4), 4, 5),
    'secondary':      ((6, 5), 5, 6),
    'secondary_link': ((6, 5), 5, 6),
    'secondary_unnumbered':      ((6, 6), 6, 6),
    'secondary_unnumbered_link': ((6, 6), 6, 6),
    'tertiary':       ((6, 7), 7, 7),
    'tertiary_link':  ((6, 7), 7, 7),
    'unclassified':   ((5, 8), 7, 7),
    'residential':    ((5, 8), 7, 7),
    'living_street':  ((5, 8), 7, 7),
    'service':        ((4, 9), 7, 7),
    'service_minor':  ((4, 9), 7, 7),
    'track':          ((4, 9), 7, 7),
    'road':           ((5, 8), 7, 7),
    'pedestrian':     ((4, 9), 7, 7),
    'ferry':          ((0, 10), 10, 10),
}
DEFAULT = ((5, 8), 7, 7)
# The 2014 North American card has its Interstates and other freeways in class 0, where Europe has class 1.
MARKET_CLASSES = {'usa': {'motorway': ((7, 0), 0, 3), 'motorway_link': ((7, 0), 0, 3)}}
_EUR_CLASSES = dict(CLASSES)

def use_market(name):
    """The class table of a market; '' or None puts the European one back."""
    CLASSES.clear(); CLASSES.update(_EUR_CLASSES); CLASSES.update(MARKET_CLASSES.get(name or '', {}))

use_market(clarion_format.MARKET)
# A ramp's class is not its road's: factory code 3 is on classes 6-9 only (0 of 49,962 class 0-2 links), class 6
# where level 4 carries the slip and 7 where not; codes 2 and 6 are class 2. rd_build names the kind: 'slip:trunk_link'.
RAMPS = {'slip6': ((6, 6), 6, 6), 'slip': ((6, 7), 7, 7), 'connector': ((7, 2), 2, 3), 'loop': ((7, 2), 2, 3)}
# A ring's class is its level's, not its road's: 6 on level 4, 7 on level 2 only, 9 on level 1 only (82,244 of 82,244 factory rings have one class).
RAMPS.update(ring6=((6, 6), 6, 6), ring7=((6, 7), 7, 7), ring9=((4, 9), 7, 7))
# A minor way level 2 needs to be one net (rd_build.lift_ways) is class 7 on both levels, as a level-2 road must be.
RAMPS.update(lift=((6, 7), 7, 7))
# A minor way that joins a part of level 4 to the rest of it (rd_build.join_levels) is class 6 there, as the
# road a factory ferry lands on is: 276 of 579 level-4 landings on the 2014 QY7 card, which has 137 km above class 6.
RAMPS.update(lift6=((6, 6), 6, 6))
# a one-way street: the factory has no one-way class-8 link, 0 of 4,991,469 steps on QY8 B50R058R, 18% of class 9
RAMPS.update(oneway9=((4, 9), 7, 7))

def highway(kind):
    """The highway value of a road kind, without the ramp kind in front."""
    return kind.rpartition(':')[2]

# Factory classes 3 to 5 are numbered roads: every level-4 link of them carries a route number,
# 260,899 of 260,899 on the QY8 card and 210,300 of 210,300 on QY7. A main street without one is class 6.
UNNUMBERED = {'secondary': 'secondary_unnumbered', 'secondary_link': 'secondary_unnumbered_link'}

def road_kind(hw, ref):
    """The CLASSES key of a way: its highway value, or the unnumbered one when it has no ref."""
    return hw if ref else UNNUMBERED.get(hw, hw)

def layer_class(hw, level, layer=None):
    """(layer, class) for one OSM highway value at level 1 or 2."""
    (l1, c1), c2, _ = RAMPS[hw.partition(':')[0]] if hw and ':' in hw else CLASSES.get(hw, DEFAULT)
    if level == 1:
        lay, cls = l1, c1
    else:
        cls = c2
        lay = 0 if cls == 10 else (7 if cls < 3 else 6)   # a ferry stays in layer 0 at L2 too
    return (layer if layer is not None else lay), cls

def restyled(styles):
    """Per link, whether its header carries a style word: the first always, a later one only
    where it changes. A QY7 tile repeats it on every link: 994,267 of 994,481 unchanged
    links of the factory B58R050R."""
    return [FMT.style_every_link or n == 0 or styles[n] != styles[n - 1] for n in range(len(styles))]

INSIDE = 0x0200     # word 3 bits 11-9 = 1: a link inside a junction, between the carriageways of a divided road

def shape_words(chain, nodes, name_off=0xffff, level=1, cls=None, styles=None, dirs=None, gs=None, ring=False, upper=(), slip=False, inside=False, country=None):
    """Section-1 shape words for one link chain: start point, then each link's header and
    points, with 0x1000/0x0800 on x marking ends (docs/GEOMETRY.md) and bits 15-13 of a link's
    first x counting the words of the link header before it, [style] key [G] lid. The unit
    walks a string backwards by them, (x >> 13) + 2 words per point (Navi.exe 0x4fa680, the
    ring walk that starts guidance), so a style and a G word give 4, not 0x4000 | 0x2000:
    one short and guidance falls silent after its first prompt. Factory B48R058R: 557 of 557
    headers with style and G carry 4, 342,473 of 342,473 with style and no G carry 3. The one-way sense is OR'd into bits 15-14 of y.

    gs (level 1 only) maps a node occurrence to its guidance word G: occurrence n is the
    start node of link n, occurrence len(chain) the chain's last node. The occurrence's y
    gets bit 0x1000 and G follows its key word.

    upper: the upper-level links the chain is part of, highest level first, one word each
    (UPPER_LEVEL[level] | link id). The unit finds an upper-level route link's level-1 links
    by them (Navi.exe 0x34bf3c, 0x34d3e4)."""
    if cls is None: cls = 8 if level == 1 else 7
    if styles is None or level != 1: styles = [style_word(None)] * len(chain)
    if dirs is None: dirs = [0] * len(chain)
    if gs is None or level != 1: gs = {}
    fresh = restyled(styles)
    def dirbits(n):
        d = dirs[n]
        return 0x4000 if d > 0 else 0x8000 if d < 0 else 0
    # word 3 bits 14-12 = 7 on factory ring strings (Koln 89%, UK 95%, ~0% elsewhere): the
    # 3-bit code section 2 carries in w4. Word 4: word offset of the name entry, 0xffff = none
    # 3 on a one-way slip road: factory forks are carriageway 1 in, 1 on, slip 3 (UK 897, Norway 347)
    code = 0x7000 if ring else FMT.slip_code if slip is True else slip or 0   # slip may be the code itself: 0x2000 connector, 0x6000 loop
    if inside: code |= INSIDE       # the graph's w4 carries the same bits
    if level == 1:
        w3, w5, _ = clarion_format.road_zone(FMT, country)
        out = [cls << 12, code | w3, name_off, w5, *upper, 0x0000]
    else: out = [cls << 12, code, name_off, 0x0000, *upper, 0x0000]
    sx, sy = nodes[chain[0][1]]
    out += [0x0800 | sx, 0x2800 | sy | dirbits(0) | (0x1000 if 0 in gs else 0)]
    npts = 1
    for n, (lid, a, b, inner) in enumerate(chain):
        # key placeholder: build_record overwrites it once it knows every node's other
        # occurrences in the record; 0xffff here matches a node with no twin at all
        if level == 1: out += ([styles[n]] if fresh[n] else []) + [0xffff] + ([gs[n]] if n in gs else []) + [lid]
        # a ferry link is two-way, but style_word's oneway test would still clear its bit 12
        elif n == 0: out += [FMT.ferry_style if cls == 10 else style_word(None, oneway=dirs[n] != 0), lid]
        else: out += [lid]
        pts = list(inner) + [nodes[b]]
        for k, (x, y) in enumerate(pts):
            first = k == 0; link_end = k == len(pts) - 1; chain_end = n == len(chain) - 1
            if level == 1:
                xf = ((header_words(fresh[n], n in gs) << 13 if first else 0)
                      | (0 if link_end and not chain_end else 0x1000)
                      | (0 if link_end else 0x0800))
                if link_end and not chain_end: y |= 0x2800 if fresh[n + 1] else 0x0800
                if link_end and n + 1 in gs: y |= 0x1000
            else:
                xf = ((0x4000 if n == 0 else 0x2000) if first else 0) \
                     | (0 if link_end and not chain_end else 0x1000) | (0 if link_end else 0x0800)
                if link_end and not chain_end: y |= 0x0800
            out += [xf | x, y | dirbits(n)]; npts += 1
    # tail word: the chain's last node's key (build_record fills it in); 0xffff default = no twin
    if level == 1: out += [0xffff] + ([gs[len(chain)]] if len(chain) in gs else [])
    body = [0x8000 | npts] + out
    return [len(upper) << 13 | len(body) + 1] + body

UPPER_LEVEL = {2: 0x2000, 4: 0x6000, 5: 0x8000}   # level code, top three bits of an upper-link word
# Bit 14 of a shape's point-count word: the road is in its country's traffic (TMC) location
# table. The traffic module lists only such shapes (Navi.exe 0x4de924). Never written here:
# factory shapes in a country with no table (Belarus, Albania) have it clear too.
TRAFFIC = 0x4000
# Level 4 takes numbered roads only: every level-4 link of classes 3-5 is numbered on QY7 (210,300 of 210,300).
NUMBERED = {0, 1, 3, 4, 5}
JUNCTIONS = ('roundabout', 'circular')

# Level 5 is whole routes, about 44% of the level-4 road km (43% on the QY7 card, 46% on QY8).
# Ferries are not counted: a ferry follows the roads it lands on.
LEVEL5_SHARE = 0.44
# Level 5 falls with the class: motorway and trunk km are on it at 79% (QY7) and 84% (QY8) of
# their level-4 km, the next class at 18 and 25%, the one after at 9 and 15%.
LEVEL5_TOP = 3         # routes of this class or better go first
# E-roads are on it almost whole, in every class: of the level-4 road km the 2014 QY7 card labels
# with an E number, level 5 has 97% in Finland (class 4: 102 of 103 km), 98% in Sweden, 87% in
# Norway and 97% in Denmark, against 23, 33, 19 and 4% of the other numbered roads.
# The rest of the card's level 5 follows a road class OSM has no tag for (Finland: 6, 23, 22, 16
# and 13, not 2, 10, 11 or 12). A profile names the routes that must be on it, taken before the
# others ([roads] level5_routes): those the card has on level 5 across a border.
LEVEL5_FIRST = frozenset()
LEVEL5_ROUTES = None   # pick_level5 sets it; None puts every level-4 road on level 5
PIECES = None          # pick_level5 sets it: {way id: levels} of the unnumbered pieces kept
OFF5 = frozenset()     # pick_level5 sets it: ways of a level-5 route left on level 4
# A stretch of level 5 that joins nothing is no use to a search across it. The factory's level 5
# is one piece but for a few islands: 36,320 of 36,432 nodes on QY7, 82,360 of 82,538 on QY8.
LEVEL5_PART = 0.05     # a separate part stays on level 5 from this share of its km
OFF4 = frozenset()     # pick_level5 sets it: numbered ways left off the coarse levels
# A carriageway through a junction can carry a number of its own that is no level-5 route, between
# two roads that are: without it level 5 has a gap a route falls into (S52 alone on the eastbound
# road of the A4 junction west of Krakow, between A4 and S52;7). A short run of ways of the level-5
# route classes (LINK5_TOP or better) with both ends on level 5 goes up with them. On the 13 stock
# QY7 tiles of FI, SE, NO and DK no class 1-3 road of another number lies between two level-5
# roads: the factory numbers the piece as the route (route 25 runs on to E6 at Halmstad, where OSM
# has the 0.4 km between as E 6.05 alone). Class 4 and 5 runs of another number stay off: 3 of
# 5 and 11 of 12 there.
LINK5_KM = 3.0
LINK5_TOP = 3
ON5 = frozenset()      # pick_level5 sets it: ways off the level-5 routes by their ref that are on level 5 (a link between two, an E-road by int_ref)
# {way id: levels} of a road set made of countries picked one by one (way_levels); when set,
# it is the pick, and LEVEL5_ROUTES, PIECES and the rest are not read
WAY_LEVELS: dict | None = None
JOINED: dict = {}      # rd_build.join_levels sets it: {way id: levels} of the ways that join a part of level 4 or 5 to its net
RING_LEVELS = {}       # rd_build.ring_kinds sets it: {way id: levels} of the ways of a ring whose ways disagreed
# A numbered secondary road (class 5) is a level-2 road: on the factory tiles 0.1 to 2.2% of
# class-5 link ends have a level above in Finland and Britain, 10 and 24% on two Norwegian
# tiles, where class 3 has 91% and up. A profile lifts them all, or names the routes that go up.
LIFT_SECONDARY = False
LIFT_ROUTES = frozenset()
# A lifted road that stops where the road itself goes on is a dead end only the coarse graph
# has. Factory level 4: 2 of 640 lifted dead ends on QY7 are at a place the level-2 road goes on,
# and 0.03% (QY7) and 0.4% (QY8) of nodes have one link. A short one is taken off; a long one
# serves a place and stays.
STUB_KM = 1.0

def coarse_levels(hw, ref=None, junction=None, wid=None):
    """The coarse levels that carry a level-2 link of this way, highest first. Class 6, a
    main street with no number, stays off, and so does class 5 unless the profile lifts it. An unnumbered motorway, trunk or primary way goes
    in where it joins numbered roads (PIECES); ferries go in as the factory's do."""
    if hw.startswith('loop:'): return ()    # factory code 6 has no upper link: 11,408 of 11,411
    if wid in RING_LEVELS: return RING_LEVELS[wid]
    if WAY_LEVELS is not None and wid is not None: return WAY_LEVELS.get(wid, ())
    if wid in JOINED: return JOINED[wid]
    hw = highway(hw)                        # a ramp goes up with the roads it joins, whatever its own class
    cls = CLASSES.get(hw, DEFAULT)[1]
    if cls not in NUMBERED and cls != 10 or wid in OFF4: return ()
    if not ref:
        if cls == 10: return (4,) if wid in OFF5 else (5, 4)
        if PIECES is not None: return PIECES.get(wid, ())
        return (5, 4) if hw.endswith('_link') or junction in JUNCTIONS else ()
    if cls == 5 and not LIFT_SECONDARY and not LIFT_ROUTES & set(routes(ref)): return ()
    # a numbered ferry is part of its route: level 5 only with the rest of it
    if LEVEL5_ROUTES is None: return (5, 4)
    if wid in ON5: return (5, 4)
    return (5, 4) if LEVEL5_ROUTES & set(routes(ref)) and wid not in OFF5 else (4,)

def level5_state(state=None):
    """What pick_level5 decided, as JSON can hold it; given one, set it. A build picks once
    for all its cells and each cell's process takes the pick from there."""
    global LEVEL5_ROUTES, PIECES, OFF5, OFF4, ON5, WAY_LEVELS, JOINED
    if state is None:
        return dict(routes=None if LEVEL5_ROUTES is None else sorted(LEVEL5_ROUTES),
                    pieces=None if PIECES is None else [[k, list(v)] for k, v in PIECES.items()],
                    off5=sorted(OFF5), off4=sorted(OFF4), on5=sorted(ON5),
                    joined=[[k, list(v)] for k, v in JOINED.items()],
                    ways=None if WAY_LEVELS is None else [[k, list(v)] for k, v in WAY_LEVELS.items()])
    JOINED = {k: tuple(v) for k, v in state.get('joined', ())}
    WAY_LEVELS = None if state.get('ways') is None else {k: tuple(v) for k, v in state['ways']}
    LEVEL5_ROUTES = None if state['routes'] is None else set(state['routes'])
    PIECES = None if state['pieces'] is None else {k: tuple(v) for k, v in state['pieces']}
    OFF5, OFF4, ON5 = frozenset(state['off5']), frozenset(state['off4']), frozenset(state['on5'])

def routes(ref):
    """The route numbers of one ref tag ('4;13' is on two routes)."""
    return [re.sub(r'^E\s+', 'E', t.strip()) for t in ref.split(';') if t.strip()]

def way_routes(w):
    """The routes a way is on: those of its ref, then the E-roads of its int_ref. Finland tags
    the national number alone as ref (E4 from Keminmaa to Tornio is ref=29, int_ref=E 4)."""
    out = routes(w.get('ref') or '')
    for r in routes(w.get('int_ref') or ''):
        m = re.fullmatch(r'E0*(\d+)', r)          # E 04 and E 4 are one road
        if m and 'E' + m.group(1) not in out: out.append('E' + m.group(1))
    return out

def route_rank(route):
    """E-roads first, then numbers by tier, fewest digits first."""
    m = re.fullmatch(r'E(\d+)', route)
    if m: return (0, 0, int(m.group(1)), route)
    if route.isdigit(): return (1, len(str(int(route))), int(route), route)
    return (2, 0, 0, route)

def route_class(ways):
    """The class most of a route's km are in."""
    km = collections.defaultdict(float)
    for w in ways: km[CLASSES.get(w['hw'], DEFAULT)[1]] += way_km(w['nodes'])
    return max(km, key=lambda c: (km[c], -c))

def way_km(nodes):
    return sum(math.hypot((b[0] - a[0]) * math.cos(math.radians((a[1] + b[1]) / 2)), b[1] - a[1])
               for a, b in zip(nodes, nodes[1:])) * 111.32

def bridging(pieces, roads):
    """The pieces whose two ends each touch a road or another piece kept, after dead ends are
    taken off one by one until none is left, so a chain of pieces between two roads stays."""
    on_road = {tuple(p) for w in roads for p in w['nodes']}
    at = collections.defaultdict(set)
    for k, w in enumerate(pieces):
        for p in w['nodes']: at[tuple(p)].add(k)
    alive = set(range(len(pieces)))
    def held(k, p): return p in on_road or any(j != k and j in alive for j in at[p])
    todo = list(alive)
    while todo:
        k = todo.pop()
        if k not in alive: continue
        pts = [tuple(p) for p in pieces[k]['nodes']]
        if pts[0] == pts[-1]:
            # a closed way (a roundabout) has no ends: two of its points must be held
            if len({p for p in pts if held(k, p)}) >= 2: continue
        elif held(k, pts[0]) and held(k, pts[-1]): continue
        alive.discard(k)
        for p in pieces[k]['nodes']: todo += at[tuple(p)] & alive
    return [pieces[k] for k in sorted(alive)]

def parts(ways):
    """The ways in connected parts, two ways joined wherever they share a point."""
    root = list(range(len(ways)))
    def find(k):
        while root[k] != k: root[k] = root[root[k]]; k = root[k]
        return k
    first = {}
    for k, w in enumerate(ways):
        for p in w['nodes']: root[find(k)] = find(first.setdefault(tuple(p), k))
    out = collections.defaultdict(list)
    for k, w in enumerate(ways): out[find(k)].append(w)
    return list(out.values())

def stubs(lifted, ways, limit=None):
    """Ids of the lifted ways in runs under `limit` km that end where a road goes on and no
    other lifted way is, each run taken back to the first point another lifted way holds.
    Ferries and closed ways are never part of one."""
    limit = STUB_KM if limit is None else limit
    used = collections.Counter(p for w in ways for p in {tuple(q) for q in w['nodes']})
    at = collections.defaultdict(set)
    for k, w in enumerate(lifted):
        for p in w['nodes']: at[tuple(p)].add(k)
    gone = set()
    def others(k, p): return [j for j in at[p] if j != k and j not in gone]
    changed = True
    while changed:
        changed = False
        for k, w in enumerate(lifted):
            if k in gone or w['hw'] == 'ferry': continue
            pts = [tuple(p) for p in w['nodes']]
            if pts[0] == pts[-1]: continue
            for end, far in ((pts[0], pts[-1]), (pts[-1], pts[0])):
                if others(k, end) or used[end] < 2: continue
                run, km, cur, tip = [], 0.0, k, far
                while True:
                    cp = [tuple(p) for p in lifted[cur]['nodes']]
                    if lifted[cur]['hw'] == 'ferry' or any(j not in run for p in cp if p != tip for j in others(cur, p)): run = None; break
                    run.append(cur); km += way_km(lifted[cur]['nodes'])
                    nxt = [j for j in others(cur, tip) if j not in run]
                    if km >= limit or len(nxt) != 1: break
                    cur = nxt[0]; cp = [tuple(p) for p in lifted[cur]['nodes']]
                    if tip not in (cp[0], cp[-1]): break
                    tip = cp[-1] if cp[0] == tip else cp[0]
                if run and km < limit:
                    gone.update(run); changed = True
                    break
    return {lifted[k]['id'] for k in gone}

def pick_level5(ways, share=LEVEL5_SHARE):
    """Set PIECES and LEVEL5_ROUTES. Level 4 keeps the unnumbered pieces between its roads;
    level 5 takes whole routes, LEVEL5_FIRST and the E-roads, then the better class first by
    route_rank, until it has `share` of the level-4 road km, then the pieces between its own roads and the ferries that
    land on them. Returns (level-5 km, level-4 km), ferries counted in both."""
    global LEVEL5_ROUTES, PIECES, OFF5, OFF4, ON5, JOINED
    LEVEL5_ROUTES, PIECES, OFF5, OFF4, ON5, JOINED = set(), {}, frozenset(), frozenset(), frozenset(), {}
    numbered = [w for w in ways if w.get('ref') and coarse_levels(w['hw'], w['ref'])]
    ferries = [w for w in ways if not w.get('ref') and w['hw'] == 'ferry']
    pieces = [w for w in ways if not w.get('ref') and CLASSES.get(w['hw'], DEFAULT)[1] in NUMBERED]
    pieces4 = bridging(pieces, numbered + ferries)
    OFF4 = frozenset(stubs(numbered + ferries + pieces4, ways))
    numbered = [w for w in numbered if w['id'] not in OFF4]
    pieces4 = bridging([w for w in pieces4 if w['id'] not in OFF4], numbered + ferries)
    road4 = sum(way_km(w['nodes']) for w in numbered + pieces4)
    km4 = road4 + sum(way_km(w['nodes']) for w in ferries)
    km5 = 0.0
    per = collections.defaultdict(list)
    for w in numbered:
        for r in way_routes(w): per[r].append(w)
    tier = {r: LEVEL5_TOP if route_rank(r)[0] == 0 else max(route_class(per[r]), LEVEL5_TOP) for r in per}
    taken = set()
    for r in sorted(per, key=lambda r: (r not in LEVEL5_FIRST, tier[r], route_rank(r))):
        if km5 >= share * road4 and r not in LEVEL5_FIRST: break
        LEVEL5_ROUTES.add(r)
        for w in per[r]:
            if id(w) not in taken: taken.add(id(w)); km5 += way_km(w['nodes'])
    roads5 = [w for w in numbered if id(w) in taken] + ferries
    pieces5 = bridging(pieces4, roads5)
    # small separate parts go back to level 4, and the pieces that only joined them with them
    whole = parts(roads5 + pieces5)
    size = [sum(way_km(w['nodes']) for w in part) for part in whole]
    # so do ferries that land on no level-5 road, whatever their length: 238 of 238 such factory lines are off level 5
    off = [w for part, km in zip(whole, size)
           if km < LEVEL5_PART * sum(size) and km < max(size) or all(w['hw'] == 'ferry' for w in part) for w in part]
    OFF5 = frozenset(w['id'] for w in off)
    roads5 = [w for w in roads5 if w['id'] not in OFF5]
    pieces5 = bridging([w for w in pieces5 if w['id'] not in OFF5], roads5)
    OFF5 |= stubs(roads5 + pieces5, ways)
    roads5 = [w for w in roads5 if w['id'] not in OFF5]
    pieces5 = bridging([w for w in pieces5 if w['id'] not in OFF5], roads5)
    rest = [w for w in numbered if id(w) not in taken and CLASSES.get(w['hw'], DEFAULT)[1] <= LINK5_TOP]
    links = [w for part in parts(rest) for w in bridging(part, roads5 + pieces5)
             if sum(way_km(v['nodes']) for v in part) < LINK5_KM]
    # a way on a level-5 route by its int_ref alone: coarse_levels is given its ref, so its id says it
    by_e = [w for w in roads5 if w.get('ref') and not LEVEL5_ROUTES & set(routes(w['ref']))]
    ON5 = frozenset(w['id'] for w in links + by_e)
    roads5 += links
    pieces5 = bridging([w for w in pieces4 if w['id'] not in OFF5], roads5)
    km5 = sum(way_km(w['nodes']) for w in roads5 + pieces5)
    PIECES = {w['id']: (4,) for w in pieces4}
    PIECES.update({w['id']: (5, 4) for w in pieces5})
    return km5, km4

def way_levels(ways):
    """[[way id, levels]] of the ways the coarse levels carry, as pick_level5 left them: one
    country's pick, kept per way so that it holds the same in a road set joined with others."""
    return [[w['id'], list(lv)] for w in ways
            if (lv := coarse_levels(w['hw'], w.get('ref'), w.get('junction'), w['id']))]


def joined_way_levels(picks):
    """WAY_LEVELS from several countries' way_levels. A way cut at a border is in two of them
    under one id; it takes the most levels either gives, so the road goes on across."""
    out = {}
    for pick in picks:
        for wid, lv in pick:
            if len(lv) > len(out.get(wid, ())): out[wid] = tuple(lv)
    return out


def coarse_words(hw, ref=None, junction=None, wid=None):
    """Header words for the level-5 and level-4 links over a level-2 link of this way, highest
    level first, ids left 0: lev_graph.fill_coarse_words writes them once the coarse graph exists."""
    return [UPPER_LEVEL[lv] for lv in coarse_levels(hw, ref, junction, wid)]

def header_words(fresh, has_g):
    """Words of one link header: [style] key [G] lid."""
    return 2 + (1 if fresh else 0) + (1 if has_g else 0)

def point_words(chain, level=1, styles=None, gs=None, head=0):
    """[(word offset, link id, role)] for every point shape_words writes; role is start, end or vertex.
    head: upper-link words in the shape's header."""
    fresh = restyled(styles or [None] * len(chain)) if level == 1 else [False] * len(chain)
    if gs is None or level != 1: gs = {}
    out = [(7 + head, chain[0][0], 'start')]
    q = 9 + head
    for n, (lid, a, b, inner) in enumerate(chain):
        q += header_words(fresh[n], n in gs)
        for k in range(len(inner) + 1):
            out.append((q, lid, 'end' if k == len(inner) else 'vertex')); q += 2
    return out

def key_slots(chain, styles=None, gs=None, head=0):
    """Level-1 only. Per node occurrence in one shape chain: (key slot offset, x-word
    offset, node index), both relative to the shape's own word 0 (its length word). The
    key slot is where a ring pointer gets WRITTEN (one per link header, the link's start
    node, plus one for the chain's last node, landing on the shape's trailer word); the
    x-word offset is what a pointer TO this occurrence must read (the card points at a
    node's coordinate pair, not at another node's key slot: in one factory record key 02bc
    -> w722 lands on w722's x word). len(chain)+1 entries, in the
    order the firmware would read them off the card. A G word, when gs has one for the
    occurrence, sits at key slot + 1."""
    fresh = restyled(styles or [None] * len(chain))
    if gs is None: gs = {}
    q = 9 + head; px = 7 + head; slots = []
    for n, (lid, a, b, inner) in enumerate(chain):
        slots.append((q + (1 if fresh[n] else 0), px, a))
        q += header_words(fresh[n], n in gs) + 2 * (len(inner) + 1)
        px = q - 2   # this link's end point (the next occurrence's x word)
    slots.append((q, px, chain[-1][2]))
    return slots

def identical_node_keys(chains, styles, at, order, gs=None, heads=None):
    """{absolute word offset in `unit`: key value} for every node-record key slot across a
    whole level-1 0x00fa record (measured on factory parcels a40c d03e, a73c d34c, a8ef
    cd6c: a ring in every case, 222,878 of 222,878 three-member groups and 27,827 of 27,827
    larger ones checked over two factory tiles). Each occurrence of a node points at the
    x word of the occurrence just before it in record word order; the first occurrence
    wraps to the last. 0xffff when a node has no other occurrence in this record (true for
    every parcel-edge node: the factory links those across the tile boundary into the
    neighbouring record, which we don't do here). at[i] is each chain's shape offset within
    `unit`; order is the chain indices in the sequence build_record actually laid them out
    in (ascending by layer, not by chain index, so it is not the same as sorted(at))."""
    occ = []   # (slot abs offset, x-word abs offset, node index), true record order
    for i in order:
        for slot, xoff, nid in key_slots(chains[i], styles[i] if styles[i] else None, gs.get(i) if gs else None,
                                         heads[i] if heads else 0):
            occ.append((at[i] + slot, at[i] + xoff, nid))
    by_node = collections.defaultdict(list)
    for k, (_, _, nid) in enumerate(occ):
        by_node[nid].append(k)
    out = {}
    for nid, ks in by_node.items():
        if len(ks) == 1:
            out[occ[ks[0]][0]] = 0xffff
        else:
            for p, k in enumerate(ks):
                out[occ[k][0]] = occ[ks[p - 1]][1]   # previous occurrence's x word; p=0 wraps to the last
    return out

def country_codes(country):
    """A record's ISO 3166 codes from one number or several, rising as the factory lists them
    (12,390 of 12,390 border records on the 45 tiles of the 2014 QY7 card)."""
    codes = [country] if isinstance(country, int) or country is None else sorted(set(country))
    assert codes and all(codes), 'a record needs its ISO 3166 country code'
    return codes

def item_words(shape, level=1, name_off=0xffff, country=None, area=None):
    """Names sub-table item for a shape; word 5 is the ISO 3166 country code. area is the
    three area codes a QY7 item ends in at both levels, or None for the QY8 forms."""
    assert country, 'item_words needs the country code'
    npts = shape[1] & 0x3fff   # word 1 is 0x8000 | points
    if area is not None: return [0x8000, 9, 0x8000 | (2 * max(0, npts - 2)), 6, 0x0bc0, country, *area]
    if level == 1: return [0x8000, 9, 0x8000 | (2 * max(0, npts - 2)), 6, 0x0bc0, country, 0xe, 8, 0xd]
    named = name_off != 0xffff
    return [0x8000, 9, 0x8000 | (2 * max(0, npts - 2)), 6, 0x0bc0, country, 1, 1 if named else 0, name_off if named else 0]

def tail_items(n):
    """Level-1 tail run items for n = shapes + links: chunks of at most 127, each (count << 8) | 1."""
    items = []
    while n > 0:
        take = min(127, n)
        items.append((take << 8) | 1)
        n -= take
    return items

def tail_count(items):
    """shapes + links from a tail's run items; only type-1 items (bit 15 clear) are counted."""
    return sum(x >> 8 for x in items if not x & 0x8000 and x & 0xff == 1)

def tail_of(plain):
    """A built record's tail: (item count, items). Level 1 only; (0, []) without a tail."""
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    off, cnt = w[17], w[18]
    if off == 0xffff: return 0, []
    tail = w[2 * off: 2 * off + 2 * cnt]
    return tail[1], list(tail[8:8 + tail[1]])

def junctions(chains):
    """Nodes of a parcel that three or more links meet at."""
    deg = collections.Counter()
    for c in chains:
        for lid, a, b, inner in c: deg[a] += 1; deg[b] += 1
    return sum(1 for n in deg.values() if n >= 3)

@dataclass
class LastRecord:
    items: list[Any] = field(default_factory=list)
    index: dict[str, Any] = field(default_factory=dict)

LAST = LastRecord()   # what the latest build_record call laid out

def build_record(level, y0, x0, row, col, nodes, chains, layer=None, name_off=0xffff, name_offs=None, hws=None,
                 styles=None, country=None, dirs=None, gs=None, rings=None, area=None, uppers=None, slips=None, insides=None,
                 countries=None, areas=None):
    """A level-1 or level-2 road-shape record and its compressed form, shapes grouped by layer.
    uppers: each chain's upper-link words (shape_words).
    country: the record's, or the two of a border parcel. countries, areas: each chain's own
    country and area codes for its names item, where they differ from the record's.

    gs, level 1 only: {chain index: {node occurrence: G}} as shape_words takes it. G is the
    link-word index of the occurrence's section-4 sub-record, which depends on this record's
    layout; the layout does not depend on G's value, so build twice: once with placeholder
    values to read the node word offsets off LAST.index, then with the real ones."""
    codes = country_codes(country)
    # a third and fourth country go after w21 and move the unit a dword (B50R058R: 208 616 752
    # and 208 440 616 752, unit at 12)
    more = codes[2:] + [0] * (len(codes) % 2 if len(codes) > 2 else 0)
    head = 11 + len(more) // 2
    if hws is None: hws = [None] * len(chains)
    lc = [layer_class(hw, level, layer) for hw in hws]
    if styles is None: styles = [None] * len(chains)
    if dirs is None: dirs = [None] * len(chains)
    if gs is None or level != 1: gs = {}
    if uppers is None: uppers = [()] * len(chains)
    heads = [len(u) for u in uppers]
    shapes = [shape_words(c, nodes, name_offs[i] if name_offs else name_off, level, lc[i][1], styles[i], dirs[i], gs.get(i),
                          ring=bool(rings and rings[i]), upper=uppers[i], slip=slips[i] if slips else False,
                          inside=bool(insides and insides[i]), country=countries[i] if countries else codes[0])
              for i, c in enumerate(chains)]
    if level == 1: unit = [junctions(chains)] + [0xffff, 0x0000] * 12 + [0x0000]; first = 1
    else: unit = [0xffff, 0x0000] * 11; first = 0   # no count word
    order = []; at = {}
    for lay in sorted({l for l, _ in lc}):
        grp = [i for i, (l, _) in enumerate(lc) if l == lay]
        unit[first + 2 * lay] = len(unit) // 2       # offset in dwords from the unit start
        unit[first + 1 + 2 * lay] = len(grp)
        for i in grp: at[i] = len(unit); unit += shapes[i]
        if len(unit) % 2: unit.append(0)   # a group of odd word count is padded, as shipped units are
        order += grp
    if len(unit) % 2: unit.append(0)
    if level == 1:   # identical-node key chain, computed with the whole record in view
        for off, key in identical_node_keys(chains, styles, at, order, gs, heads).items():
            unit[off] = key
    per_row, per_col = {1: (32, 32), 2: (8, 8)}[level]
    code = clarion_bg.parcel_code(level, y0 * per_row + row, x0 * per_col + col)
    nlinks = sum(len(c) for c in chains)
    items = tail_items(len(shapes) + nlinks)
    tail = [0x0004, len(items), 0xffff, 0x0000, 0xffff, 0x0000, 0xffff, 0x0000] + items
    if len(tail) % 2: tail.append(0)
    if not FMT.tail_runs: tail = []   # nothing here is restricted, and QY7 then has no tail
    if level == 1:
        w = [code[0], code[1], 0x00fa, 0x347a, 0x2aef, 0, 0, head, len(unit) // 2, 0xffff, 0, 0xffff, 0, 0xffff, 0, 0xffff, 0,
             head + len(unit) // 2 if tail else 0xffff, len(tail) // 2, clarion_format.record_zone(FMT, codes), codes[0], codes[1] if len(codes) > 1 else 0]
        plain = struct.pack('>%dH' % (22 + len(more)), *w, *more) + struct.pack('>%dH' % len(unit), *unit) + struct.pack('>%dH' % len(tail), *tail)
    else:
        w = [code[0], code[1], 0x00fa, 0xffff, 0xffff, 0, 0, head, len(unit) // 2, 0xffff, 0, 0xffff, 0, 0xffff, 0, 0xffff, 0,
             0xffff, 0, 0, codes[0], codes[1] if len(codes) > 1 else 0]
        plain = struct.pack('>%dH' % (22 + len(more)), *w, *more) + struct.pack('>%dH' % len(unit), *unit)
    comp = FMT.deflate(plain)
    LAST.items = [item_words(shapes[i], level, (name_offs[i] if name_offs else name_off),
                             countries[i] if countries else codes[0], areas[i] if areas else area)
                  for i in order]
    # where each chain landed, in record words: the address files point at these
    LAST.index = dict(code=code, unit=2 * w[7], shapes=[
        dict(chain=i, at=2 * w[7] + at[i], layer=lc[i][0], cls=lc[i][1], length=len(shapes[i]),
             points=[(2 * w[7] + at[i] + o, lid, role) for o, lid, role in point_words(chains[i], level, styles[i], gs.get(i), heads[i])])
        for i in sorted(at)])
    return plain, comp

def occurrence_words(index):
    """{chain index: [record word offset of each node occurrence's x word]} from a LAST.index."""
    return {S['chain']: [o for o, _, role in S['points'] if role in ('start', 'end')] for S in index['shapes']}

STRING_HDR = {0: 7, 2: 8, 4: 9, 6: 10}   # words from the length word to the first point, by the type in word 0's top nibble

def link_strings(plain):
    """Every link string of a level-1 0x00fa record with its node records, in the factory's
    grammar: [dict(at, typ, layer, pts, tail)], pts =
    [(x-word offset, x, y, x flags, y flags, node)], node = dict(style, key, G, seq) on the
    first point and on every point whose y has bit 0x0800, and dict(key, G) for the last
    point, whose key is the tail word and whose G follows it when its y has bit 0x1000.
    Offsets are record words; the key space the card uses is offset - 22."""
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    g = 2 * w[7]
    out = []
    for li in range(12):
        off, cnt = w[g + 1 + 2 * li], w[g + 2 + 2 * li]
        if off == 0xffff: continue
        i = g + 2 * off
        for _ in range(cnt):
            typ, ln = w[i] >> 12, w[i] & 0xfff
            if typ not in STRING_HDR: raise ValueError('link string type %d at word %d' % (typ, i))
            r = w[i:i + ln]; npts = r[1] & 0xfff; j = STRING_HDR[typ]; pts = []
            for k in range(npts):
                x, y = r[j], r[j + 1]; xo = i + j; j += 2; node = None
                if k == 0 or y & 0x0800:
                    style = None
                    if y & 0x2000: style = r[j]; j += 1
                    key = r[j]; j += 1; G = None
                    if y & 0x1000: G = r[j]; j += 1
                    seq = r[j]; j += 1
                    node = dict(style=style, key=key, G=G, seq=seq)
                pts.append((xo, x & 0x7ff, y & 0x7ff, x >> 11, y >> 11, node))
            tail = tuple(r[j:])
            if tail and pts[-1][5] is None:
                xo, x, y, xf, yf, _ = pts[-1]
                pts[-1] = (xo, x, y, xf, yf, dict(style=None, key=tail[0], G=tail[1] if yf & 2 and len(tail) > 1 else None, seq=None))
            out.append(dict(at=i, typ=typ, layer=li, hdr=tuple(r[2:STRING_HDR[typ]]), pts=pts, tail=tail))
            i += ln
    return out

def parse_record(plain, level=1):
    """Shapes of a 0x00fa record, parsed with the factory's own grammar.
    Returns (code, unit start, [shape dicts])."""
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    assert w[2] == 0x00fa, hex(w[2])
    g = 2 * w[7]
    shapes = []
    layers, t0 = (12, 1) if level == 1 else (11, 0)    # level 1 has a count word before the pairs
    for li in range(layers):
        off, cnt = w[g + t0 + 2 * li], w[g + t0 + 1 + 2 * li]
        if off == 0xffff: continue
        p = g + 2 * off
        for _ in range(cnt):
            if p >= len(w): break
            L = w[p] & 0x1fff
            h = 7 + (1 if w[p] & 0x2000 else 0) + (2 if w[p] & 0x4000 else 0)
            end = min(p + L - (1 if level == 1 else 0), len(w) - 1 if level == 1 else len(w))
            pts = {p + h: ('start', None)}
            q = p + h + 2; prev_y = w[p + h + 1]; links = []; styles = []; ends = []; style = None
            cur = (w[p + h] & 0x7ff, w[p + h + 1] & 0x7ff)
            while q + 2 < end:
                if prev_y & 0x2000: style = w[q]; q += 1
                styles.append(style)
                if level == 1: q += 1                   # val
                if prev_y & 0x1000: q += 1
                lid = w[q]; q += 1; links.append(lid)
                if pts[p + h][1] is None: pts[p + h] = ('start', lid)
                first = cur
                while q + 1 <= end and q + 1 < len(w) and len(pts) < (w[p + 1] & 0x3fff):
                    x, y = w[q], w[q + 1]; q += 2
                    last = not x & 0x1000 or q >= end or len(pts) + 1 == (w[p + 1] & 0x3fff)
                    pts[q - 2] = ('end' if last else 'vertex', lid)
                    prev_y = y; cur = (x & 0x7ff, y & 0x7ff)
                    if not x & 0x1000: break
                ends.append((first, cur))
            if level == 1 and prev_y & 0x1000: end -= 1   # the last node carries a G word after its tail key
            shapes.append(dict(at=p, length=L, layer=li, cls=w[p + 2] >> 12, name=w[p + 4], points=pts, links=links,
                               styles=styles, ends=ends, ok=q == end and len(pts) == (w[p + 1] & 0xff)))
            p += L
    return (w[0], w[1]), g, shapes

def names_section(labels, items, base=(b'', 0)):
    """Names section: road-label entries plus one sub-table item per shape. Returns (bytes, {label: word offset}).
    base: (label bytes, count) already in the record, kept in front so their offsets still hold.
    items None leaves the sub-table out, as a QY7 level-5 record does."""
    import struct as _s
    body = base[0]; offs = {}
    for name in labels:
        text = FMT.label(name)
        if len(text) % 2: text += b'\0'
        offs[name] = (24 + len(body)) // 2
        body += _s.pack('>HHHHH', ROAD_LABEL, FMT.label_flags, 0, 0, len(text)) + text
    while len(body) % 4: body += b'\0'
    if items is None:
        return _s.pack('>HH', 6, base[1] + len(labels)) + b'\xff\xff\x00\x00' * 5 + body, offs
    sub = _s.pack('>HH', 8, len(items)) + b'\xff\xff\x00\x00' * 3 + b''.join(_s.pack('>9H', *it) for it in items)
    while len(sub) % 4: sub += b'\0'
    hdr = _s.pack('>HH', 6, base[1] + len(labels)) + b'\xff\xff\x00\x00' + _s.pack('>HH', (24 + len(body)) // 4, len(items)) + b'\xff\xff\x00\x00' * 3
    return hdr + body + sub, offs

def chains_from_links(links, way_of, chain=False):
    """One shape per link, or (chain=True) consecutive links of one way merged into a chain."""
    chains = []
    for lid, (i, j, _) in enumerate(links, start=1):
        if chain and chains and way_of.get(lid) == way_of.get(lid - 1) and chains[-1][-1][2] == i:
            chains[-1].append((lid, i, j, []))
        else:
            chains.append([(lid, i, j, [])])
    return chains
