#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the offsets that tie a parcel's section-4 record to its 0x00fa road record.

A wrong one hangs guidance in the car, so every link is walked both ways: ring keys land on
a node record at the same x,y and come back round; each G names a sub-record whose node
key names that node back; each (flag, ref) names the node record next along the approach
link string; an entry's dir counts the ring steps from the sub-record's node to the in
link's and names the side its far node lies on; a group header names the side the out link
leaves on; sub-records come in key order with a contiguous chain and a text block the
header agrees with. A lane list is checked by lane_problems. On our tiles every sign must
also come back out of read_sign and every lane exit out of read_lanes, ports of the unit's
readers. Works on our tiles and on factory ones (mmap walk, no read_tile).

It also counts the lane entries the unit would draw: written, readable, drawn, and why the
rest drop. lane_fate ports the gates between the reader and the screen (Navi.exe G214).

    sec4_check.py tile.DAT [--sidecar side.json] [-v] [--factory]

--factory relaxes the one check factory data does not meet, that every occurrence of an
x,y is on one ring; it keeps a flyover's two nodes apart.
"""
import collections, math, os, re, struct, sys, zlib
from collections.abc import Sequence
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_format, fa_encode, sec4_write
from tile_scan import TileScan


def read_sign(road, sec4, in_node, in_dir, out_node, out_dir):
    """The unit's signpost reader (Navi.exe 0x53a484): (status, text, in-link words).
    road: words of the 0x00fa record from its geometry unit on; sec4: words of the section-4
    record. Nodes are word offsets into road; in_dir and out_dir are 0 for travel in storage
    order, 1 against it. Status 4 is no sign, 1 a bad node. It stops at the first entry that fits, and
    reads a group's count from two bits and at most 50 list words, as the unit does."""
    if road[out_node] & 0x1800 == 0x1800: return 1, None, None
    y = road[out_node + 1]
    if not y & 0x1000: return 4, None, None
    L = road[out_node + 3 + (y >> 13 & 1)]
    if sec4[L + 6] == 0xffff: return 4, None, None
    hops, cur = 0, out_node
    if in_node != out_node:
        for hops in range(1, 17):
            cur = road[cur + 2 + (road[cur + 1] >> 13 & 1)]
            if cur in (in_node, 0xffff): break
    xf = road[in_node] & 0x1800
    if xf == 0x1800: return 1, None, None
    side = 1 if xf == 0x0800 else 2 if xf == 0x1000 else 2 - in_dir
    p = L + sec4[L + 6]
    for _ in range(sec4[L + 7]):
        fits = (sec4[p] >> 12 & 3) in (2 - (out_dir == 0), 3); count = sec4[p] & 3; p += 2
        for _ in range(count):
            n, size = min(sec4[p + 1] & 0xff, 50), min(sec4[p] & 0xff, 127)
            q = p + (6 if sec4[p] & 0x2000 else 3)
            p = q + n
            if fits and size and sec4[q] >> 12 == hops and sec4[q] >> 10 & 3 == side:
                t = sec4[6] + sec4[p]
                raw = struct.pack('>%dH' % ((size + 1) // 2), *sec4[t:t + (size + 1) // 2])[:size]
                return 0, raw[:-1] if size > 1 and raw.endswith(b'\0') else raw, sec4[q:q + n]
            p += 1
    return 0, None, None

def ext_word(sec4, L):
    """Where the unit looks for a sub-record's extended-record word (Navi.exe 0x5388c0), or
    None: after the key, past the signpost groups if it has any. The forms we write only."""
    if sec4[L + 12] & 0xc000 != 0x4000: return None
    if any(sec4[L + i] != 0xffff and sec4[L + i + 1] for i in (2, 4, 8, 10)): return None
    p = L + 16
    if sec4[L + 6] != 0xffff and sec4[L + 7]:
        p = L + sec4[L + 6]
        for _ in range(sec4[L + 7]):
            n = sec4[p] & 7; p += 2
            for _ in range(n): p += (6 if sec4[p] & 0x2000 else 3) + (sec4[p + 1] & 0xff) + 1
    return p + 1


def read_lanes(road, sec4, in_node, in_dir, out_node, out_dir):
    """The unit's lane reader (Navi.exe 0x53b81c and 0x53b440): (status, [(lanes, masks,
    route)]), one per entry that fits the in link; masks are those of the exits it keeps and
    route indexes the one the out link takes, or is None. Arguments and status as read_sign.
    The arrows the unit then works out from the road shapes are not ported."""
    xf = road[in_node] & 0x1800
    if xf == 0x1800: return 1, []
    end = 2 if xf == 0x0800 else 1 if xf == 0x1000 else 1 + in_dir
    y = road[in_node + 1]
    if not y & 0x1000: return 4, []
    at = ext_word(sec4, road[in_node + 3 + (y >> 13 & 1)])
    if at is None: return 4, []
    E = sec4[at]
    if sec4[E + 8] == 0xffff or not sec4[E + 9]: return 4, []
    out = []; status = 0; q = E + sec4[E + 8]
    for _ in range(sec4[E + 9]):
        if sec4[q + 1] >> 14 != 3 - end:
            masks = []; route = None; p = q + 10
            for _ in range(sec4[q + 9]):
                a, mask = sec4[p], sec4[p + 1]
                nxt = p + 4 + 2 * min(sec4[p + 2] >> 8, 8) + {1: 2, 2: 3, 3: 5}.get(a >> 9 & 7, 0)
                if mask and a >> 12:
                    node = in_node
                    for _ in range(a >> 5 & 15):
                        node = road[node + 2 + (road[node + 1] >> 13 & 1)]
                        if node == in_node: break
                    side = a >> 3 & 3
                    if side not in (1, 2): return 1, out
                    if side == out_dir + 1 and node == out_node: route = len(masks)
                    masks.append(mask)
                    if len(masks) == 16: break
                p = nxt
            status = 0 if masks else 4
            out.append((sec4[q + 2] >> 12, masks, route))
        if sec4[q] == 0xffff: break
        q = E + sec4[q]
    return status, out


Row = collections.namedtuple('Row', 'h cls rank closed code f4 f8 f5')
STRAIGHT, HALF_LEFT, HALF_RIGHT = 'straight', 'half_left', 'half_right'


def road(code):
    """Link codes that count as a road (Navi.exe 0x5eb378)."""
    return code in (0, 1, 4, 5)


def rank_of(cls, f5):
    """Rank of a class, EUR market (0x5ec790); 0x5e8aa8 zeroes it when word 3 bits 5-4 are 3."""
    return 0 if f5 == 3 or cls < 3 else 5 if cls < 8 else 11 if cls < 10 else 15


def sdiff(a, b):
    d = (a - b) % 3600
    return d - 3600 if d > 1800 else d


def adiff(a, b):
    return abs(sdiff(a, b))


def sides(rows, t, hi, ref, open_only, side=0):
    """Which side of row ref the other arms of rank up to hi lie on, within t tenths of a
    degree (0x5ea628): 1 an arm to its right, 2 to its left, 3 both. Headings grow leftwards."""
    out = 0
    for a in rows[2:]:
        if (open_only and a.closed) or a.rank > hi: continue
        d = sdiff(rows[ref].h, a.h)
        if ref == 1 and d == 0: continue
        if side in (0, 2) and -t <= d <= 0: out |= 2
        if side in (0, 1) and 0 <= d <= t: out |= 1
    return out


def within(a, b, t):
    """0x5eb3e0 on two rows."""
    return -t < sdiff(a.h, b.h) < t


def sector(e, x):
    """Sector of the exit seen from the reversed entry, 4 straight on (0x5eb17c). The bands
    are read; their numbers come from a jump table and are taken in angle order."""
    v = (x.h - e.h - 1800) % 3600
    for k, top in enumerate((100, 200, 1350, 1700, 1900, 2250, 3400, 3500)):
        if v <= top: return k
    return 8


def passes_straight(rows):
    """0x5eb8d8 with its last argument 0."""
    e, x = rows[0], rows[1]
    if not road(x.code) or not within(e, x, 470): return False
    if not any(within(e, a, 470) and (road(a.code) or a.code == 3) for a in rows[2:]): return True
    return sides(rows, 300, 15, 1, True) == 3


def same_rank_kind(rows):
    """Crossing kind where both links are motorway rank (0x5ec80c), EUR market."""
    e, x = rows[0], rows[1]; arms = rows[2:]
    leave, stay, slip = {0: 9, 1: 10, 2: 12}.get(e.rank, 0), {0: 5, 1: 6, 2: 8}.get(e.rank, 0), {0: 13, 1: 14, 2: 16}.get(e.rank, 0)
    if sides(rows, 900, 15, 0, True) == 0 and within(e, x, 450): return 0
    first = None; road_arm = False
    for a in arms:
        if a.closed: continue
        first = a.code
        if road(a.code): road_arm = True; break
    if first is None: return 0
    if road(e.code):
        if not road(x.code):
            return stay if x.code == 2 else 0x11 if x.code == 6 else leave
        if first in (2, 3, 6): return {2: 0x17, 3: 0x16, 6: 0x15}[first]
        if any(a.cls == 3 and road(a.code) and a.f4 not in (1, 2) for a in arms): return 0
        # setting 0 taken as 1000 (0x5defa8): a class 8 or 9 road arm ends it
        if any(a.cls in (8, 9) and road(a.code) for a in arms): return 0
        if road_arm and passes_straight(rows) and sides(rows, 300, 15, 1, True) == 0: return 0
        return stay
    if not road(x.code):
        if e.code == 2 and x.code == 3: return leave
        if x.code == 6 and e.code != 6: return 0x11
        if not road_arm:
            if e.code == 3 and x.code == 3 and first in (2, 6): return 0
            return slip   # 0x16 for one three-arm case that reads an unknown row field: taken as this
    return 0 if passes_straight(rows) else stay


def crossing_kind(rows):
    """Crossing kind for a route arriving on a rank-0 link (0x5e75c8, 0x5eb72c), EUR market:
    (kind, sure). Outside the motorway rules only 0, 0x13, 0x14 and one kind 9 come back; where
    that 9 is possible sure is False, as the rules before it are not ported."""
    e, x = rows[0], rows[1]
    if sides(rows, 1800, 14, 0, False) == 0: return 0, True
    if e.f4 not in (1, 2) and x.f4 not in (1, 2):
        if x.rank < 5:
            if e.code == 2 and road(x.code):
                return (5 if any(a.rank == 0 and not a.closed for a in rows[2:]) else 0), True
            return same_rank_kind(rows), True
        # settings 0 and 4 pick 5 or 9 here; both are lane kinds
        if sides(rows, 470, 4, 0, True): return 5, True
    if road(e.code) and x.code == 6: return 9, False
    return 0, True


def lane_kind(kind, rows):
    """Case 7 of 0x555400: the lane step runs for kinds 5..17 and 23, or when 0x5e2abc is non-zero."""
    if 5 <= kind <= 17 or kind == 23: return True
    return rows[0].f5 != 2 and rows[1].f5 != 2 and (rows[0].f8 in (4, 7) or rows[1].f8 in (4, 7))


def turn_dir(rows):
    """Turn direction for a rank-0 arrival (0x5e9d10, 0x5ed50c, 0x5ed204): 0-2 right, 3 on, 4-6 left, 8 back."""
    e, x = rows[0], rows[1]
    if adiff(e.h, x.h) == 1800: return 8
    if within(e, x, 450) and (x.rank < 5 or sides(rows, 450, 15, 0, True)):
        s = sides(rows, 900, 15, 1, True)
        if s: return {1: 5, 2: 1, 3: 3}[s]
    sec = sector(e, x)
    full = collections.Counter(sector(e, a) for a in rows[2:] if not a.closed)
    if full[sec] and sec in (3, 4, 5):
        mid = (1525, 1800, 2075)[sec - 3]
        rel = lambda r: (r.h - e.h - 1800) % 3600
        near = next((a for a in rows[2:] if not a.closed and sector(e, a) == sec and abs(rel(a) - mid) < abs(rel(x) - mid)), None)
        if near is not None:
            step = 1 if rel(near) < rel(x) else -1
            if not full[sec + step]: sec += step
    # setting 4 taken as 0 (0x5defa8): sectors 7 and 8 turn back
    return (0, 0, 1, 2, 3, 4, 5, 8, 8)[sec]


def fork_pattern(rows):
    """Fork pattern of a crossing, byte 7 of its guidance entry (0x5563c4, 0x5ea908, 0x5ed5bc,
    0x5ee068, cleared by 0x554a2c), EUR market: 2-7 a two-way fork, 8/11/14 three-way, 0 none.
    The unit re-measures a three-arm crossing 30 m along its links first; that is not ported."""
    e, x = rows[0], rows[1]; n = len(rows)
    opened = [a for a in rows[2:] if not a.closed]
    if e.rank > 4 or len(opened) not in (1, 2): return 0
    pat = _fork(rows, opened, n)
    d = turn_dir(rows)
    if d in (0, 1, 2) and pat in (2, 3, 7) or d in (4, 5, 6) and pat in (4, 5, 6): return 0
    if pat > 7 and (d == 3 and pat != 14 or d in (4, 5, 6) and pat != 8 or d in (0, 1, 2) and pat != 11): return 0
    return pat


def _fork(rows, opened, n):
    e, x = rows[0], rows[1]; arm = opened[-1]
    side = lambda s=0: sides(rows, 900, 12, 1, True, s)
    if n == 4 and len(opened) == 2:
        if e.code not in (0, 1, 2) or any(adiff(r.h, e.h) > 600 for r in rows[1:]): return 0
        return 14 if side() == 3 else 8 if side(1) else 11 if side(2) else 0
    flagged_open = flagged_shut = 0
    for r in rows[1:]:
        if r.f4 in (1, 2): flagged_shut += r.closed; flagged_open += not r.closed
        d = adiff(e.h, r.h)
        if d > 450 and flagged_open and flagged_shut or d > 600 and not r.closed: return 0
    s = side(); pick = lambda left, right: left if s == 1 else right if s == 2 else 0
    dx, da = adiff(x.h, e.h), adiff(arm.h, e.h)
    by_angle = pick(2, 4) if abs(da - dx) < 50 and dx > 39 and da > 39 else pick(3, 5) if da < dx else pick(7, 6)
    ce, cx, ca = e.code, x.code, arm.code
    if ce in (0, 1):
        if cx in (0, 1): return pick(2, 4) if ca in (0, 1) else pick(7, 6) if ca in (2, 3) else 0
        if cx == 2: return pick(3, 5) if ca in (0, 1) else pick(7, 5) if ca == 2 else by_angle if ca == 3 else 0
        if cx in (3, 6): return pick(3, 5) if ca in (0, 1) else by_angle if ca in (2, 3) else 0
    elif ce == 2:
        if cx in (0, 1): return by_angle if ca in (0, 1, 2, 3) else 0
        if cx == 2: return by_angle if ca in (0, 1) else pick(2, 4) if ca == 2 else pick(7, 6) if ca == 3 else 0
        if cx in (3, 6): return by_angle if ca in (0, 1, 3) else pick(3, 5) if ca == 2 else 0
    return 0


def lanes_shown(pattern, masks, route, in_h=0, exit_h=()):
    """The lane block the unit keeps for a crossing (0x538ca0), or None when it clears it:
    {'guide': arrow of the route, 'lanes': its mask, arrow: mask}. masks are those of the
    exits the reader kept, route the index of the one the route takes; the headings, of
    the arriving link and of each exit, order a three-way fork."""
    if route is None: return None
    n = len(masks)
    two = {2: (HALF_LEFT, HALF_RIGHT), 3: (HALF_LEFT, STRAIGHT), 4: (HALF_RIGHT, HALF_LEFT), 5: (HALF_RIGHT, STRAIGHT),
           6: (STRAIGHT, HALF_LEFT), 7: (STRAIGHT, HALF_RIGHT)}
    if n == 2 and pattern in two:
        mine, other = two[pattern]
        return {'guide': mine, 'lanes': masks[route], mine: masks[route], other: masks[1 - route]}
    three = {8: (HALF_LEFT, STRAIGHT, HALF_RIGHT), 11: (HALF_RIGHT, HALF_LEFT, STRAIGHT), 14: (STRAIGHT, HALF_LEFT, HALF_RIGHT)}
    if n == 3 and pattern in three:
        mine, left, right = three[pattern]
        a, b = [i for i in range(3) if i != route]
        turn = [sdiff(in_h, h) for h in exit_h]
        if turn[a] >= turn[b]: a, b = b, a   # a is the exit further left; a tie goes to the later one
        return {'guide': mine, 'lanes': masks[route], mine: masks[route], left: masks[a], right: masks[b]}
    return None


def node_arms(strings, nodes, base, off, lat):
    """{(node offset, step): (Row fields, leave)} for each link end on the ring of node
    record off: step +1 is the link to the next point of its string, -1 to the one before.
    The heading is that first segment's. None when the ring leaves the record."""
    kx, ky = math.cos(math.radians(lat)) / 32, 1 / 48
    out = {}; cur = off
    for _ in range(17):
        if cur not in nodes: return None
        si, k = nodes[cur]; s = strings[si]; pts = s['pts']
        cls, w3 = s['hdr'][0] >> 12, s['hdr'][1]
        code = 7 if w3 >> 12 == 8 else w3 >> 12
        for step in (1, -1):
            j = k + step
            if not 0 <= j < len(pts): continue
            oneway = pts[min(k, j)][4] >> 3   # 1 forward only, 2 backward only; a factory string's last point can differ
            h = round(10 * math.degrees(math.atan2((pts[j][2] - pts[k][2]) * ky, (pts[j][1] - pts[k][1]) * kx))) % 3600
            out[(cur, step)] = (h, cls, code, w3 >> 9 & 7, w3 >> 6 & 7, w3 >> 4 & 3, oneway != (2 if step == 1 else 1))
        key = pts[k][5]['key']
        if key == 0xffff: return out
        cur = key + base
        if cur == off: return out
    return None


def crossing_rows(arms, entry, exit_):
    """The unit's table for a route through a node: the arriving link, the leaving one, then
    the other arms; an arm traffic cannot leave by is closed."""
    def row(key, h=None, closed=None):
        ah, cls, code, f4, f8, f5, leave = arms[key]
        return Row(ah if h is None else h, cls, rank_of(cls, f5), (not leave) if closed is None else closed, code, f4, f8, f5)
    rows = [row(entry, (arms[entry][0] + 1800) % 3600, False), row(exit_, closed=False)]
    return rows + [row(k) for k in arms if k not in (entry, exit_)]


WRITTEN, READABLE, DRAWN = 'written', 'readable', 'drawn'
DROPS = ('no lanes on the approach', 'reader finds none of its exits', 'approach is class 3 or more',
         'ring leaves the parcel', 'crossing kind gets no lanes', 'not a fork the unit knows',
         'fork pattern and exit count differ')


def lane_fate(strings, nodes, base, road, w, sub, lat):
    """[(fate, class of the approach)] per lane entry of a sub-record: DRAWN when some route
    through it would get lanes on screen, else the first gate that stops every route, in the
    unit's order: the class gate 0x555adc, the reader 0x53b81c, the kind gate 0x5555c4, the
    fork filter 0x538ca0. A route is any exit the entry lists; the unit needs it to be the
    guided one, which a tile cannot say, so this is the most it would draw."""
    off = sub['key'] + base; si, k = nodes[off]; out = []
    cls = strings[si]['hdr'][0] >> 12
    for e in sec4_write.lane_entries(w, sub['ext']) or ():
        best = 1
        kept = [x for x in e['exits'] if x['mask'] and x['a'] >> 12]
        in_dirs = [d for d in (0, 1) if e['end'] != 2 - d and 0 <= k + (-1 if d == 0 else 1) < len(strings[si]['pts'])]
        arms = node_arms(strings, nodes, base, off, lat)
        for d in in_dirs:
            for x in kept:
                cur = off
                for _ in range(x['hops']):
                    key = strings[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] if cur in nodes else 0xffff
                    cur = key + base if key != 0xffff else None
                    if cur == off: break
                if cur not in nodes or x['side'] not in (1, 2): continue
                try: status, read = read_lanes(road, w, off - base, d, cur - base, x['side'] - 1)
                except IndexError: continue
                hit = [(m, r) for n, m, r in read if n == e['lanes'] and r is not None and m == [y['mask'] for y in kept]]
                if status or not hit: continue
                masks, route = hit[0]
                best = max(best, 2)
                if cls >= 3 or not e['lanes']: continue
                entry, exit_ = (off, -1 if d == 0 else 1), (cur, 1 if x['side'] == 1 else -1)
                if arms is None or entry not in arms or exit_ not in arms or entry == exit_: best = max(best, 3); continue
                rows = crossing_rows(arms, entry, exit_)
                kind, sure = crossing_kind(rows)
                if not lane_kind(kind, rows): best = max(best, 4); continue
                pat = fork_pattern(rows)
                if not pat: best = max(best, 5); continue
                ring = [off] + [c for c, _ in arms if c != off]   # ring order, as the hops count it
                hs = [arms.get((ring[y['hops'] % len(ring)], 1 if y['side'] == 1 else -1), (0,))[0] for y in kept]
                if lanes_shown(pat, masks, route, rows[0].h, hs) is None: best = max(best, 6); continue
                best = 7
        if best == 7: fate = DRAWN
        elif not e['lanes']: fate = DROPS[0]
        elif best == 1: fate = DROPS[1]
        elif cls >= 3: fate = DROPS[2]
        else: fate = DROPS[best]
        out.append((fate, cls))
    return out


def key_base(plain):
    """Node keys and refs count record words from the geometry unit, 2 * w7 (22 in every record we write)."""
    return 2 * struct.unpack_from('>H', plain, 14)[0]


def on_edge(pt):
    return pt[1] in (0, 2047) or pt[2] in (0, 2047)


def nodes_of(strings):
    """{x-word offset: (string index, point index)} for every node record."""
    out = {}
    for si, s in enumerate(strings):
        for k, pt in enumerate(s['pts']):
            if pt[5] is not None: out[pt[0]] = (si, k)
    return out


def ring_problems(strings, nodes, base, strict=True):
    """Identical-node rings: every key lands on a node record with the same x,y; following
    keys returns to the start within 10 hops; and (strict) every occurrence of a point is on
    its ring. A parcel-edge node may point out of the record: the factory links it into the
    neighbouring record, we write ffff. strict is for our records, where one x,y is one node;
    the factory keeps a flyover's two nodes at one x,y on separate rings."""
    bad = []
    by_xy = {}
    for off, (si, k) in nodes.items():
        by_xy.setdefault(strings[si]['pts'][k][1:3], []).append(off)
    for off, (si, k) in nodes.items():
        pt = strings[si]['pts'][k]; key = pt[5]['key']
        if key == 0xffff:
            if len(by_xy[pt[1:3]]) > 1:
                bad.append('node w%d (%d,%d) has key ffff but %d other occurrences' % (off, pt[1], pt[2], len(by_xy[pt[1:3]]) - 1))
            continue
        seen = [off]; cur = key + base
        for _ in range(10):
            if cur not in nodes:
                if not on_edge(pt): bad.append('node w%d key %04x -> w%d is not a node record' % (off, key, cur))
                break
            si2, k2 = nodes[cur]; pt2 = strings[si2]['pts'][k2]
            if pt2[1:3] != pt[1:3]:
                if not on_edge(pt): bad.append('node w%d (%d,%d) key -> w%d (%d,%d): different point' % (off, pt[1], pt[2], cur, pt2[1], pt2[2]))
                break
            if cur == off: break
            seen.append(cur); cur = pt2[5]['key'] + base
        else:
            bad.append('node w%d: ring does not close in 10 hops' % off)
        if strict and (not bad or not bad[-1].startswith('node w%d' % off)):
            if set(seen) != set(by_xy[pt[1:3]]):
                bad.append('node w%d (%d,%d): ring has %d of %d occurrences' % (off, pt[1], pt[2], len(seen), len(by_xy[pt[1:3]])))
    return bad


def lane_problems(strings, nodes, base, fa_plain, w, sub, L, strict=True, fmt=clarion_format.DEFAULT):
    """Problems in the lane list of one sub-record: an entry's end code names the end of
    the string its node is on; every exit's hops stay on the ring and the out link has a
    point on its side; the masks cover every lane. On our tiles each exit must also come
    back out of read_lanes with its mask, no mask may be empty or name a lane the approach
    does not have, and an entry has two exits or more unless the format writes single ones."""
    try: entries = sec4_write.lane_entries(w, sub['ext'])
    except IndexError: return ['sub L=%d: the lane list at %d runs off the record' % (L, sub['ext'])]
    off = sub['key'] + base; si, k = nodes[off]; bad = []
    end = 2 if k == 0 else 1 if k == len(strings[si]['pts']) - 1 else None
    road = struct.unpack('>%dH' % ((len(fa_plain) - 2 * base) // 2), fa_plain[2 * base:]) if strict else None
    for e in entries or ():
        if end not in (None, e['end']) and (strict or e['end'] in (1, 2)):
            bad.append('sub L=%d lane entry end %d: w%d is on the other end of its string' % (L, e['end'], off))
        full = 0xffff << 16 - e['lanes'] & 0xffff; got = 0
        for x in e['exits']: got |= x['mask']
        if got & full != full: bad.append('sub L=%d: masks %04x leave one of %d lanes with no exit' % (L, got, e['lanes']))
        if strict and (got != full or not 0 < e['lanes'] <= sec4_write.MAX_LANES or e['end'] not in (1, 2)):
            bad.append('sub L=%d: lane entry end %d, %d lanes, masks %04x' % (L, e['end'], e['lanes'], got))
        if strict and len(e['exits']) < 2 and not fmt.lane_one_exit:
            bad.append('sub L=%d: lane entry with one exit' % L)
        for x in e['exits']:
            cur = off
            for _ in range(x['hops']):
                key = strings[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] if cur in nodes else 0xffff
                cur = key + base if key != 0xffff else None
                if cur == off: cur = None
            if cur not in nodes:
                bad.append('sub L=%d lane exit %04x: %d steps along the ring leave it' % (L, x['a'], x['hops'])); continue
            so, ko = nodes[cur]
            if x['side'] not in (1, 2) or not 0 <= ko + (1 if x['side'] == 1 else -1) < len(strings[so]['pts']):
                bad.append('sub L=%d lane exit %04x: w%d has no link on side %d' % (L, x['a'], cur, x['side'])); continue
            if not strict: continue
            if not x['mask']: bad.append('sub L=%d lane exit %04x has no lane' % (L, x['a']))
            try: status, read = read_lanes(road, w, off - base, e['end'] - 1, cur - base, x['side'] - 1)
            except IndexError: status, read = 1, []
            if status or not any(n == e['lanes'] and r is not None and m[r] == x['mask'] for n, m, r in read):
                bad.append('sub L=%d lane exit %04x: the reader returns status %d, %s' % (L, x['a'], status, read))
    return bad


def list_problems(strings, nodes, base, e, at):
    """Problems in an in-link list of several pairs that stays in its parcel: each ref is
    the next node record back along its string on the side the pair before names, or the
    same node on another string. at is the in link's node record of the junction."""
    side = sec4_write.LIST_BEFORE if e['dir'] & 0x0c00 == sec4_write.APPROACH_FWD else sec4_write.LIST_AFTER
    if len(e['pairs']) > sec4_write.MAX_PAIRS: return ['list of %d pairs, the unit copies %d' % (len(e['pairs']), sec4_write.MAX_PAIRS)]
    for n, (flag, ref) in enumerate(e['pairs']):
        last = n == len(e['pairs']) - 1
        if flag & ~0x0600 != (sec4_write.FLAG if last else sec4_write.LIST_NODE): return ['pair %d has flag %04x' % (n, flag)]
        to = ref + base
        if to not in nodes: return ['pair %d ref %04x is not a node record' % (n, ref)]
        (si, k), (sj, kj) = nodes[at], nodes[to]
        if side:
            step = 1 if side == sec4_write.LIST_AFTER else -1
            if sj != si or (kj - k) * step <= 0: return ['pair %d is not on the side the pair before names' % n]
            if any(strings[si]['pts'][i][5] is not None for i in range(min(k, kj) + 1, max(k, kj))):
                return ['pair %d skips a node record' % n]
        elif sj == si or strings[sj]['pts'][kj][1:3] != strings[si]['pts'][k][1:3]:
            return ['pair %d changes string away from the node' % n]
        at, side = to, flag & 0x0600
        if last and side: return ['the last pair names a side']
    return []


RING_EXITS, RING_FROM_ROAD = 'roundabout exits signed', 'with a list from a road that enters the ring'
# the lowest factory share on three QY8 tiles: 4,463 of 5,618 on B48R058R (1,540 of 1,824 and 809 of 892 on B50R058R and B58R058R)
RING_SHARE = 0.79


def _arms(strings, nodes, base, off):
    """{(node record, step): (link code, one-way, can arrive)} round the ring of keys of off, or None."""
    out = {}; cur = off
    for _ in range(17):
        if cur not in nodes: return None
        si, k = nodes[cur]; pts = strings[si]['pts']; w3 = strings[si]['hdr'][1]
        for step in (1, -1):
            if 0 <= k + step < len(pts):
                oneway = pts[min(k, k + step)][4] >> 3
                out[(cur, step)] = (7 if w3 >> 12 == 8 else w3 >> 12, oneway, oneway != (1 if step == 1 else 2))
        key = pts[k][5]['key']
        if key == 0xffff: return out
        cur = key + base
        if cur == off: return out
    return None


def ring_roads(strings, nodes, base, off, arm):
    """Node records of the roads that enter a roundabout before the exit at node record off,
    walking back from ring link arm. The other carriageway of a one-way exit is left out;
    it enters at the last node before the exit comes round again."""
    def far(cur, step):
        si, k = nodes[cur]; pts = strings[si]['pts']; j = k + step
        while 0 <= j < len(pts):
            if pts[j][5] is not None: return pts[j][0]
            j += step
    here = _arms(strings, nodes, base, off) or {}
    one_way_exit = any(a[0] != 7 and a[1] for a in here.values())
    found = []; last = []
    for _ in range(12):
        at = far(*arm)
        arms = _arms(strings, nodes, base, at) if at is not None else None
        if arms is None: return [r for r, _ in found]
        if off in {k[0] for k in arms}:
            return [r for r, oneway in found if not (one_way_exit and oneway and r in last)]
        last = [k[0] for k, a in arms.items() if a[0] != 7 and a[2]]
        found += [(k[0], a[1]) for k, a in arms.items() if a[0] != 7 and a[2]]
        on = [k for k, a in arms.items() if a[0] == 7 and a[2]]
        if len(on) != 1: break
        arm = on[0]
    return [r for r, _ in found]


def ring_tally(fa_plain, sec4_plain, lat, tally):
    """Add one parcel's signed roundabout exits to tally: RING_EXITS, those a road enters
    before in the parcel, and RING_FROM_ROAD, those with a list that runs from such a road."""
    strings = fa_encode.link_strings(fa_plain); nodes = nodes_of(strings); base = key_base(fa_plain)
    for s in sec4_write.decode(sec4_plain)['subs']:
        off = s['key'] + base
        if 'groups' not in s or off not in nodes: continue
        arms = _arms(strings, nodes, base, off)
        if arms is None: continue
        for g in s['groups']:
            out = arms.get((off, 1 if g['hdr'] >> 4 & 3 == 1 else -1))
            if out is None or out[0] == 7: continue
            roads = None; listed = set()
            for e in g['entries']:
                cur = off
                for _ in range(e['dir'] >> 12):
                    key = strings[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] if cur in nodes else 0xffff
                    cur = key + base if key != 0xffff else None
                arm = (cur, 1 if e['dir'] & 0x0c00 == sec4_write.APPROACH_BWD else -1)
                if arms.get(arm, (0,))[0] != 7: continue
                if roads is None: roads = set(ring_roads(strings, nodes, base, off, arm))
                listed |= {ref + base for _, ref in e['pairs']}
            if roads:
                tally[RING_EXITS] += 1
                tally[RING_FROM_ROAD] += bool(roads & listed)


def ring_problem(tally):
    """The message when fewer roundabout exits have a list from a road than on factory tiles, else None."""
    if tally[RING_EXITS] and tally[RING_FROM_ROAD] < RING_SHARE * tally[RING_EXITS]:
        return '%d of %d signed roundabout exits have a list that runs from a road into the ring (want %.0f%% or more)' % (
            tally[RING_FROM_ROAD], tally[RING_EXITS], 100 * RING_SHARE)
    return None


def text_problems(text, fmt=clarion_format.DEFAULT):
    """What a sign text has that the stock card's do not.

    Its fields are 0 (places), 2 (road numbers) and 4 (exit number). A number is capitals and
    digits; a via road in brackets stands among the places. An underscore is an OSM keyword
    (rest_area) and a '?' a letter the codec lacks. Every entry is read, a QY7 one too."""
    t = sec4_write.text_bytes(text).rstrip(b'\0').decode(fmt.codec, 'replace')
    fields = [f.partition('=') for f in t.split(';')]
    bad = []
    if not t or any(k not in ('0', '2', '4') or not eq or not v for k, eq, v in fields):
        bad.append('a field that is not 0=, 2= or 4= with a value')
    if any(k == '2' and not all(re.fullmatch(r'[A-Z0-9]+', p) for p in v.split(fmt.sign_sep)) for k, _, v in fields):
        bad.append('a road number that is more than capitals and digits')
    if '_' in t: bad.append('an underscore')
    if '?' in t or '\ufffd' in t: bad.append('a question mark')
    return bad


def check_pair(fa_plain, sec4_plain, sidecar_subs: Sequence[sec4_write.SubRecord] | None = None,
               strict=True, fmt=clarion_format.DEFAULT):
    """Problems in one parcel: the road record alone, then its section-4 record if any."""
    strings = fa_encode.link_strings(fa_plain)
    nodes = nodes_of(strings)
    base = key_base(fa_plain)
    bad = ring_problems(strings, nodes, base, strict)
    g_nodes = {off: strings[si]['pts'][k][5]['G'] for off, (si, k) in nodes.items() if strings[si]['pts'][k][5]['G'] is not None}
    if sec4_plain is None:
        return bad + ['node w%d carries G=%d but the parcel has no section-4 record' % (o, g) for o, g in g_nodes.items()]
    rec = sec4_write.decode(sec4_plain)
    w = struct.unpack('>%dH' % (len(sec4_plain) // 2), sec4_plain)
    if (w[0], w[1]) != struct.unpack_from('>HH', fa_plain, 0): bad.append('parcel codes differ')
    if rec['toff'] != 0xffff and w[3] != rec['toff'] - 9: bad.append('w3 %d is not text offset - 9' % w[3])
    if rec['toff'] == 0xffff and not 0 <= rec['nwords'] - 9 - w[3] < fmt.sec4_pad // 2: bad.append('w3 %d is not the record length - 9' % w[3])
    Ls = sec4_write.sub_offsets(rec['subs'])
    L = sec4_write.FIRST_L
    for n in range(len(rec['subs'])):
        if L != Ls[n]: bad.append('sub %d at L=%d, layout says %d' % (n, L, Ls[n]))
        L = w[L]
        if L == 0xffff and n + 1 < len(rec['subs']): bad.append('chain ends after sub %d of %d' % (n + 1, len(rec['subs'])))
    keys = [s['key'] for s in rec['subs'] if 'groups' in s or 'ext' in s]
    if keys != sorted(keys): bad.append('sub-record keys not in increasing order: %s' % keys)
    signed = {}
    for n, s in enumerate(rec['subs']):
        if 'groups' not in s and 'ext' not in s: continue
        off = s['key'] + base
        if off not in nodes: bad.append('sub L=%d key %04x -> w%d is not a node record' % (Ls[n], s['key'], off)); continue
        si, k = nodes[off]; nd = strings[si]['pts'][k][5]
        if nd['G'] != Ls[n]: bad.append('sub L=%d key -> w%d whose G is %s' % (Ls[n], off, nd['G']))
        signed[off] = Ls[n]
        if 'ext' in s: bad += lane_problems(strings, nodes, base, fa_plain, w, s, Ls[n], strict, fmt)
        J = strings[si]['pts'][k][1:3]
        end = 1 if k == 0 else 2 if k == len(strings[si]['pts']) - 1 else None
        if 'groups' not in s: continue
        arms = _arms(strings, nodes, base, off) if strict and not on_edge(strings[si]['pts'][k]) else None
        for g in s['groups']:
            out_side = g['hdr'] >> 4 & 3
            if out_side not in (1, 2) or end not in (None, out_side):
                bad.append('sub L=%d group header %02x: the out link cannot leave on side %d' % (Ls[n], g['hdr'], out_side))
            if arms is not None and len(arms) == 2:
                bad.append('sub L=%d: a sign at w%d, where only two links meet' % (Ls[n], off))
            if strict and len(g['entries']) > sec4_write.MAX_ENTRIES:
                bad.append('sub L=%d group of %d entries, the unit reads %d' % (Ls[n], len(g['entries']), sec4_write.MAX_ENTRIES))
            for e in g['entries']:
                if e['dir'] & 0x0c00 not in (sec4_write.APPROACH_FWD, sec4_write.APPROACH_BWD):
                    bad.append('sub L=%d dir %04x has no approach bits' % (Ls[n], e['dir']))
                # dir bits 15-12: ring steps from this node record to the in link's
                cur = off
                for _ in range(e['dir'] >> 12):
                    key = strings[nodes[cur][0]]['pts'][nodes[cur][1]][5]['key'] if cur in nodes else 0xffff
                    cur = key + base if key != 0xffff else None
                    if cur == off: cur = None   # round the ring and back: the unit stops counting here
                if cur is None or cur not in nodes:
                    bad.append('sub L=%d dir %04x: %d steps along the ring leave it' % (Ls[n], e['dir'], e['dir'] >> 12)); continue
                ii, ki = nodes[cur]
                in_end = sec4_write.APPROACH_BWD if ki == 0 else sec4_write.APPROACH_FWD if ki == len(strings[ii]['pts']) - 1 else None
                if in_end not in (None, e['dir'] & 0x0c00):
                    bad.append('sub L=%d dir %04x: the in link is on the other side of w%d' % (Ls[n], e['dir'], cur))
                if strict:
                    road = struct.unpack('>%dH' % ((len(fa_plain) - 2 * base) // 2), fa_plain[2 * base:])
                    try:
                        got = read_sign(road, w, cur - base, int(e['dir'] & 0x0c00 == sec4_write.APPROACH_BWD), off - base, out_side - 1)[1]
                    except (IndexError, struct.error):
                        got = None
                    want = sec4_write.text_bytes(e['text'])
                    if got != (want[:-1] if len(want) > 1 and want.endswith(b'\0') else want):
                        bad.append('sub L=%d dir %04x: the reader returns %r' % (Ls[n], e['dir'], got and got[:24]))
                bad += ['sub L=%d text %r: %s' % (Ls[n], e['text'][:40], p) for p in text_problems(e['text'], fmt)]
                if len(e['pairs']) != 1:
                    if strict: bad += ['sub L=%d dir %04x: %s' % (Ls[n], e['dir'], p) for p in list_problems(strings, nodes, base, e, cur)]
                    continue
                _, ref = e['pairs'][0]
                if nodes.get(ref + base, (None,))[0] != ii:
                    bad.append('sub L=%d dir %04x: ref %04x is not on the in link of w%d' % (Ls[n], e['dir'], ref, cur))
                roff = ref + base
                if roff not in nodes: bad.append('sub L=%d ref %04x -> w%d is not a node record' % (Ls[n], ref, roff)); continue
                ai, ka = nodes[roff]; a = strings[ai]
                kj = [i for i, pt in enumerate(a['pts']) if pt[1:3] == J]
                if not kj: bad.append('sub L=%d ref -> w%d: string w%d does not pass the node' % (Ls[n], roff, a['at'])); continue
                kj = kj[0]
                if kj == ka: bad.append('sub L=%d ref -> w%d is the node itself' % (Ls[n], roff)); continue
                lo, hi = sorted((ka, kj))
                if any(a['pts'][i][5] is not None for i in range(lo + 1, hi)):
                    bad.append('sub L=%d ref -> w%d: another node record between it and the node' % (Ls[n], roff))
                want = sec4_write.APPROACH_FWD if ka < kj else sec4_write.APPROACH_BWD
                if e['dir'] & 0x0c00 != want and e['dir'] & 0x0c00 in (sec4_write.APPROACH_FWD, sec4_write.APPROACH_BWD):
                    bad.append('sub L=%d dir %04x disagrees with the ref side' % (Ls[n], e['dir']))
    for off, G in g_nodes.items():
        if signed.get(off) != G: bad.append('node w%d G=%d names no sub-record with that key' % (off, G))
    if sidecar_subs is not None:
        want = sec4_write.encode(sec4_write.SignpostRecord(code=(w[0], w[1]), country=w[8], subs=sidecar_subs), fmt)
        if want != sec4_plain: bad.append('record differs from the sidecar')
    return bad


def lane_tally(fa_plain, sec4_plain, lat, tally):
    """Add one parcel's lane entries to tally: WRITTEN, READABLE, DRAWN, each drop reason,
    and ('class', fate, class of the approach)."""
    strings = fa_encode.link_strings(fa_plain); nodes = nodes_of(strings); base = key_base(fa_plain)
    w = struct.unpack('>%dH' % (len(sec4_plain) // 2), sec4_plain)
    road = struct.unpack('>%dH' % ((len(fa_plain) - 2 * base) // 2), fa_plain[2 * base:])
    for s in sec4_write.decode(sec4_plain)['subs']:
        if 'ext' not in s or s['key'] + base not in nodes: continue
        for fate, cls in lane_fate(strings, nodes, base, road, w, s, lat):
            tally[WRITTEN] += 1; tally[fate] += 1; tally[('class', fate, cls)] += 1
            if fate != DROPS[1]: tally[READABLE] += 1


def check_tile(path, sidecar=None, verbose=False, strict=True, lanes=None):
    """(parcels checked, section-4 records, [problem strings]) over a whole tile. lanes, a
    Counter, takes the lane_tally of every parcel."""
    signs = {}
    with open(path, 'rb') as f: fmt = clarion_format.of_header(f.read(0x1000))
    if sidecar:
        _, per = sec4_write.load_signs(sidecar, fmt)
        signs = {(y * 32 + r, x * 32 + c): subs for (y, x), m in per.items() for (r, c), subs in m.items()}
    probs = []; n4 = 0; npar = 0
    with TileScan(path) as t:
        fa = {}
        for r in t.records(section=1, level=1, even_only=True):
            if not r.is_zlib: continue
            d = zlib.decompressobj(); head = d.decompress(r.raw(), 6)
            if struct.unpack_from('>H', head, 4)[0] != 0x00fa: continue
            fa[struct.unpack_from('>HH', head, 0)] = r
        s4 = {}
        for r in t.records(section=4):
            if r.n > 65536 or not r.is_zlib: continue
            try: p = r.plain()
            except zlib.error: continue
            if len(p) < 24 or struct.unpack_from('>H', p, 4)[0] != 9: continue
            s4[struct.unpack_from('>HH', p, 0)] = p
        for code, p in s4.items():
            # road_strip keeps a country-only record where the factory had one, roads or not
            if code not in fa and any('groups' in s or 'ext' in s for s in sec4_write.decode(p)['subs']):
                probs.append('%04x %04x: section-4 record for a parcel with no 0x00fa record' % code)
        for code, r in fa.items():
            npar += 1
            p4 = s4.get(code)
            if p4 is not None: n4 += 1
            row, col = decode_code(code)
            try:
                bad = check_pair(r.plain(), p4, signs.get((row, col)) if signs else None, strict, fmt)
            except (ValueError, IndexError, zlib.error) as e:
                bad = ['not checked: %s' % e]
            probs += ['%04x %04x: %s' % (code + (b,)) for b in bad]
            if lanes is not None and p4 is not None:
                try: lane_tally(r.plain(), p4, row / 48, lanes)
                except (ValueError, IndexError, KeyError, zlib.error): lanes['not counted'] += 1
                try: ring_tally(r.plain(), p4, row / 48, lanes)
                except (ValueError, IndexError, KeyError, zlib.error): lanes['roundabout exits not counted'] += 1
            if verbose and p4 is not None: print('%04x %04x: %d sub-records, %d problems' % (code + (len(sec4_write.decode(p4)['subs']), len(bad))))
        for key in signs:
            if sec4_write.parcel_code(*key) not in s4: probs.append('sidecar parcel %s has no section-4 record' % (key,))
    return npar, n4, probs


def decode_code(code):
    """(row, col) back from a level-1 parcel code, the inverse of sec4_write.parcel_code."""
    w0, w1 = code
    row = ((w0 >> 8) & 0x7f) * 64 + ((w0 >> 4) & 0xf) * 4 + (w0 & 3)
    col = (w1 >> 8) * 64 + ((w1 >> 4) & 0xf) * 4 + (w1 & 3)
    return row, col


if __name__ == '__main__':
    import cli_help; cli_help.help_exit(__doc__)
    argv = sys.argv[1:]
    side = None
    if '--sidecar' in argv:
        i = argv.index('--sidecar'); side = argv[i + 1]; del argv[i:i + 2]
    verbose = '-v' in argv
    if verbose: argv.remove('-v')
    strict = '--factory' not in argv
    if not strict: argv.remove('--factory')
    lanes = collections.Counter()
    npar, n4, probs = check_tile(argv[0], side, verbose, strict, lanes)
    print('%s: %d road parcels, %d with a section-4 record, %d problems' % (argv[0].split('/')[-1], npar, n4, len(probs)))
    print('  lane entries: %d written, %d readable, %d would be drawn' % (lanes[WRITTEN], lanes[READABLE], lanes[DRAWN]))
    for why in DROPS + ('not counted',):
        if lanes[why]: print('    %6d %s' % (lanes[why], why))
    for fate in (WRITTEN, DRAWN):
        by = {c: sum(n for k, n in lanes.items() if isinstance(k, tuple) and k[2] == c and fate in (WRITTEN, k[1])) for c in range(16)}
        if lanes[fate]: print('    %s by class of the approach: %s' % (fate, ', '.join('%d: %d' % (c, n) for c, n in by.items() if n)))
    print('  %s: %d, %d %s' % (RING_EXITS, lanes[RING_EXITS], lanes[RING_FROM_ROAD], RING_FROM_ROAD))
    if ring_problem(lanes): probs.append(ring_problem(lanes))
    for p in probs[:40]: print('  ' + p)
    sys.exit(1 if probs else 0)
