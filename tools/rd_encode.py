#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Encode a section-2 (road) level-1 record and directory from a node/link graph.

Graph: nodes [(x, y)] in parcel units, links [(i, j, length_m)]. The per-entry words `a`
(travel time) and `b` (length) are scaled values: bits 13-12 a multiplier code, bits 11-0
the value. KIWI 1.22 10.10.2 says the unit is 4**m; the factory cards double per step
instead (codes 0-2: 1, 2, 4 m and 0.1, 0.2, 0.4 s, exact against L1 shape lengths and
L2-over-L1 sums on B30R070R, B48R060R and LEV3456R). Code 3 is 20 m and 4 s: its smallest
values are 820 and 410, and a ferry's fixed metres per time step holds across all four codes.
"""
import math, os, struct, sys
from dataclasses import dataclass
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import clarion_bg, clarion_format, clarion_tile, fa_encode

FMT = clarion_format.DEFAULT   # set by rd_build from the profile

CLASS = 0x0898
END_FLAG = 0x2000    # on the link-id word of the entry at the link's drawn last point
MAX_LINK_ID = END_FLAG - 1
MAXVAL = 0xffd       # 0xfff means infinite and 0xffe unknown, so a real value stops below them

# Speed per class when the way has no maxspeed and the profile assumes none: medians of Iceland's posted ways.
SPEED_KMH = {
    'motorway': 90, 'motorway_link': 50,
    'trunk': 90, 'trunk_link': 50,
    'primary': 70, 'primary_link': 50,
    'secondary': 50, 'secondary_link': 50,
    'secondary_unnumbered': 50, 'secondary_unnumbered_link': 50,
    'tertiary': 50, 'tertiary_link': 50,
    'unclassified': 50,
    'residential': 30,
    'living_street': 15,
    'service': 30,
    'service_minor': 10,
    'track': 15,
    'road': 30,
    'pedestrian': 15,
}
DEFAULT_SPEED_KMH = 50

def posted_kmh(maxspeed, unit='km/h'):
    """A way's own maxspeed in km/h (a bare number read in `unit`), or None. Shares its parsing
    with fa_encode.speed_limit."""
    p = fa_encode.parse_speed(maxspeed, unit)
    if p is None: return None
    v = round(fa_encode.to_kmh(*p))
    return v if 1 <= v <= 200 else None

def speed_of(hw, maxspeed=None, unit='km/h', assumed=None):
    """km/h for one link: the posted speed, else the profile's assumed one (assumed_speeds.py),
    else the class default."""
    if hw == 'ferry': return FMT.ferry_kmh   # the factory's time is its length over a constant, whatever the crossing
    v = posted_kmh(maxspeed, unit)
    if v is not None: return v
    return assumed or SPEED_KMH.get(fa_encode.highway(hw), DEFAULT_SPEED_KMH)

# Stock QY7 counts most slip km at 70 or less and every loop at 30; at the posted limit, off and on again ties with the road.
RAMP_KMH = {'slip': 70, 'slip6': 70, 'loop': 30}

# [roads] avoid_4wd_roads: slow enough that a route takes such a road only where it has to.
AVOID_KMH = 30

def travel_kmh(hw, maxspeed=None, unit='km/h', assumed=None, avoid=False):
    """km/h a link's travel time is counted at: speed_of, taken up to the next of the format's
    speed bands, and no more than RAMP_KMH on a ramp. The stock card writes a speed class, not
    the posted limit: a road signed 80 is counted at 90. An avoided road counts at AVOID_KMH at most,
    whatever is posted."""
    v = speed_of(hw, maxspeed, unit, assumed)
    if hw == 'ferry': return v
    if avoid: v = min(v, AVOID_KMH)
    if not FMT.speed_bands: return v
    v = min(v, RAMP_KMH.get(hw.partition(':')[0], v))
    return next((b for b in FMT.speed_bands if v <= b), FMT.speed_bands[-1])

LENGTH_UNITS = (1, 2, 4, 20)        # metres per value step by multiplier code
TIME_UNITS = (1, 2, 4, 40)          # tenths of a second per value step by multiplier code

def scaled(q, units=LENGTH_UNITS):
    """(code, value) with value <= MAXVAL, the smallest code that fits. q is in base units."""
    for m, u in enumerate(units):
        v = max(1, round(q / u))
        if v <= MAXVAL: return m, v
    raise ValueError('quantity %r does not fit the multiplier codes' % q)

def unscaled(word, units=LENGTH_UNITS):
    return (word & 0xfff) * units[(word >> 12) & 3]

# Bits 14-15 of a level-2 length word: a per-link code the factory sets on 95% of L2 ends, the same
# at both ends, 0 on 81% of L1 ends. Its meaning is not decoded; this is the factory's commonest
# value per link class (B48R060R + B30R070R, census.txt), 0 where it has none.
L2_LENGTH_TOP = {1: 0, 2: 0, 3: 1, 4: 1, 5: 3, 6: 1, 7: 3, 10: 2}

def cost_words(length_m, kmh, reserved=True, length_top=0):
    """The entry's (travel time, length) word pair; generated L1 sets KIWI's reserved bit."""
    secs = length_m / (kmh / 3.6)
    mt, t = scaled(secs * 10, TIME_UNITS)
    mb, b = scaled(length_m, LENGTH_UNITS)
    assert mb < 4 or not length_top, 'length multiplier collides with the top bits'
    return (0x8000 if reserved else 0) | (mt << 12) | t, (length_top << 14) | (mb << 12) | b

def class_word(cls, country=None):
    """The link class word: class in the high byte, then 0x10 | class, class alone from
    FMT.class_plain up (a ferry in X08-03). X08-03 sets bit 7 too where the country has daylight saving."""
    return cls << 8 | (0x10 if cls < FMT.class_plain else 0) | clarion_format.road_zone(FMT, country)[2] | cls

def pair_slot(cls):
    """Pair index at u4..u25 for a node class: 0-2 at u6, 3-7 at u8, 8 at u10, 9 at u12, 10 and up at u24."""
    return 1 if cls <= 2 else 2 if cls <= 7 else 3 if cls == 8 else 4 if cls == 9 else 10

def unit_head(ncls, degree, end_cls=None):
    """Unit 0's 26 header words from each node's class and its count of real link ends (parcel-edge connections excluded).
    end_cls, per node the class of each real end's link: counts ends by those (X08-02) instead of by the node's class."""
    pairs = [[0, 0] for _ in range(11)]
    for i, (c, d) in enumerate(zip(ncls, degree)):
        pairs[pair_slot(c)][0] += 1
        if end_cls is None:
            pairs[pair_slot(c)][1] += d
        else:
            for e in end_cls[i]: pairs[pair_slot(e)][1] += 1
    nn, nl = len(ncls), sum(degree)
    assert all(n < 0x10000 and l < 0x10000 for n, l in pairs), 'a pair overflows its u16'
    return [nn >> 16, nn & 0xffff, nl >> 16, nl & 0xffff] + [w for p in pairs for w in p]

def record_head(level, y0, x0, row, col, units, country):
    """The record header: parcel code, two zero dwords, five unit pairs, then the ISO 3166 code
    of each country in the parcel. `units` holds the offsets of a one-country record (27 words);
    each further country moves them one word."""
    codes = fa_encode.country_codes(country)
    if level in (4, 5):
        m = {4: 2, 5: 8}[level]
        code = clarion_bg.parcel_code(level, 2 * (y0 + m * row), 2 * (x0 + m * col))
    else:
        per_row, per_col = {1: (32, 32), 2: (8, 8)}[level]
        code = clarion_bg.parcel_code(level, y0 * per_row + row, x0 * per_col + col)
    hdr = list(code) + [0, 0, 0, 0]
    out = struct.pack('>6H', *hdr)
    for off, ln in units + [(0xffffffff, 0)] * (5 - len(units)):
        out += struct.pack('>II', off if off == 0xffffffff else off + len(codes) - 1, ln)
    return out + struct.pack('>%dH' % len(codes), *codes), hdr

def link_id(lid, level, row, col):
    """lid, or the build stops: past 13 bits an id runs into the end flag and reads back as another link's."""
    if not 0 < lid <= MAX_LINK_ID:
        raise SystemExit('level %d parcel (%d, %d): link id %d does not fit the 13 bits a graph entry has (1 to %d); '
                         'the parcel holds too many links of one class' % (level, row, col, lid, MAX_LINK_ID))
    return lid


def node_classes(nodes, links, link_cls):
    """A node's class is the lowest class among its links."""
    ncls = [None] * len(nodes)
    for (i, j, _), c in zip(links, link_cls):
        for n in (i, j):
            ncls[n] = c if ncls[n] is None else min(ncls[n], c)
    return ncls

def build_record(level, y0, x0, row, col, nodes, links, compress=True, speeds=None, country=None, ids=None):
    order = sorted(range(len(nodes)), key=lambda i: (nodes[i][0], nodes[i][1]))
    pos = {old: new for new, old in enumerate(order)}
    adj = {i: [] for i in range(len(nodes))}
    for k, (i, j, length) in enumerate(links):
        lid = link_id(ids[k] if ids else k + 1, level, row, col)
        a, bw = cost_words(length, speeds[k] if speeds else DEFAULT_SPEED_KMH)
        for end, other in ((i, j), (j, i)):
            adj[end].append((pos[other], lid | (END_FLAG if end == j else 0), a, bw))
    body = []
    for old in order:
        x, y = nodes[old]; ents = adj[old]
        assert ents, 'isolated node'
        assert len(ents) <= 15, 'node %r has %d entries, too many for the count nibble' % (nodes[old], len(ents))
        body += [(len(ents) << 12) | x, (CLASS & 0xf) << 12 | y, 0]
        for other, lid, a, bw in ents:
            body += [other, 0, 0, lid, CLASS, a, bw]
    unit = unit_head([CLASS & 0xf] * len(nodes), [len(adj[o]) for o in order]) + body
    out, _ = record_head(level, y0, x0, row, col, [(0x1b, len(unit))], country)
    assert len(out) == 54
    out += struct.pack('>%dH' % len(unit), *unit)
    if not compress: return out, out          # level-2 records ship raw
    return out, FMT.deflate(out)

def oneway_bits(d):
    """The w5 bits for a link's (i end, j end): d = 1 one-way i to j, -1 j to i, 0 both ways.
    Traffic leaves the 0x4000 end and arrives at the 0x8000 end."""
    return (0x4000, 0x8000) if d > 0 else (0x8000, 0x4000) if d < 0 else (0, 0)

PROHIBITED = 0xff     # regulation flag (bit 7) + passage code 0x7f, "not allowed unconditionally"

def regulation_word(entry_index):
    """One regulation record: byte 0 entry-side link number (bits 7-4, 15 = all entries), exit
    nibble clear in X08-03 and 3 in X08-02, byte 1 the flag plus passage code."""
    assert 0 <= entry_index <= 15
    return (entry_index << 12) | FMT.reg_exit << 8 | PROHIBITED

ALL_ENTRIES = 15      # the from nibble that names every entry at the node

def oneway_regulations(adj, real):
    """{(node, entry number): [regulation words]} around one-way links: the arriving entry
    gets no-entry-from-anyone, every entry beside a leaving one gets barred from it. X08-02
    writes no word on the arriving entry and none from a leaving entry to itself."""
    out = {}
    own = FMT.oneway_end_words
    for nd, ents in adj.items():
        leaving = [k for k in range(real[nd]) if ents[k][5] == 0x4000 and k <= 14]
        for k in range(real[nd]):
            if ents[k][5] == 0x8000:
                if own: out[(nd, k)] = [regulation_word(ALL_ENTRIES)]
                continue
            words = [regulation_word(j) for j in leaving if own or j != k]
            if words: out[(nd, k)] = words
    return out

def regulation_order(words, k):
    """Entry k's regulation words sorted by from-entry, cyclically from k + 1, so a
    prohibition from the entry itself comes last."""
    return sorted(words, key=lambda w: ((w >> 12) - k - 1) % 16)

MIRROR_SIDE = {0x8000: lambda row, col: col << 6,              # top -> row 0
               0xa000: lambda row, col: row << 14,             # right -> col 0
               0xc000: lambda row, col: (3 << 14) | (col << 6),  # bottom -> row 3
               0xe000: lambda row, col: (row << 14) | (3 << 6)}  # left -> col 3

def mirror_cell(cell, side):
    """The twin's L2 cell across a parcel border: own cell with the border row or column flipped."""
    return MIRROR_SIDE[side](cell >> 14, (cell >> 6) & 3)

@dataclass
class EdgeRegs:
    written: int = 0
    dropped: int = 0
    covered: int = 0


# turn regulations of the last build_record_edges call
edge_regs = EdgeRegs()


def build_record_edges(level, y0, x0, row, col, nodes, links, edges, compress=True, classes=None,
                       speeds=None, regs=None, country=None, dirs=None, ids=None, oneway_regs=True,
                       l2_twin=None, class_codes=None, node_flags=None, link_w4=None, l1_pair=None, l1_next=None,
                       integrated=None, tops=None, link_countries=None):
    """build_record with parcel-edge connections: edges = {node index: (side bits, twin index,
    twin's L1 child index or None)}. Level 1 ships zlib; level 2 raw, as two parts, the second a
    per-node connection table.
    l2_twin: [bool] aligned with nodes, True where the node also exists at level 2 (0x2000).
    l1_pair: [(cell word, child index) or None] aligned with nodes, level 2 only: the node's
    L1 twin, as the loader's child-cell table wants it (table[block.w2 & 0x3fff] = block).
    l1_next: [(from a, from b)] aligned with links, level 2 only: the L1 node next along the
    link from each end's L1 twin; the descent (0x33aabc) looks that index up among the twin's
    L1 entries and dereferences NULL when it is not one of them.
    tops: per link, the length word's bits 14-15 where the caller knows them, else None.
    link_countries: per link, where its road lies; the record's first country when not given."""
    lands = link_countries or [fa_encode.country_codes(country)[0]] * len(links)
    codes = (class_codes if class_codes is not None else
             [fa_encode.layer_class(hw, level)[1] for hw in classes] if classes else
             [8 if level == 1 else 7] * len(links))
    cls_of = [class_word(c, land) for c, land in zip(codes, lands)]
    ncls = node_classes(nodes, links, [c & 0xf for c in cls_of])
    # every level orders nodes by class then x, y, as the factory does; rd_build and lev_graph
    # index their nodes the same way
    order = sorted(range(len(nodes)), key=lambda i: (ncls[i], nodes[i][0], nodes[i][1]))
    pos = {old: new for new, old in enumerate(order)}
    adj = {i: [] for i in range(len(nodes))}
    slot = {}
    for k, (i, j, length) in enumerate(links):
        lid = link_id(ids[k] if ids else k + 1, level, row, col)
        # only L1-only links set the travel-time reserved bit: factory L1 97% of them, integrated
        # chain links none (B58R060R 18,418/18,418), L2 0.1%. An integrated L1 link also takes its
        # L2 link's length-top code (b bits 14-15), same chains, same count.
        integ = bool(integrated[k]) if integrated else False
        a, bw = cost_words(length, speeds[k] if speeds else DEFAULT_SPEED_KMH, level == 1 and not integ,
                           tops[k] if tops and tops[k] is not None else
                           L2_LENGTH_TOP.get(cls_of[k] & 0xf, 0) if level == 2 or integ else 0)
        low = cls_of[k] & 0xff
        ow = oneway_bits(dirs[k] if dirs else 0)
        for end, other in ((i, j), (j, i)):
            slot[(end, k)] = len(adj[end])
            adj[end].append((pos[other], lid | (END_FLAG if end == j else 0), ncls[other] << 8 | low, a, bw,
                             ow[0] if end == i else ow[1], link_w4[k] if link_w4 else 0,
                             l1_next[k][0 if end == i else 1] if l1_next else None))
    real = {i: len(v) for i, v in adj.items()}
    edge_child = {}
    for i, e in edges.items():
        side, twin = e[0], e[1]
        edge_child[i] = e[2] if len(e) > 2 else None
        # the edge entry's cost words carry the real entry's top bits: travel time bit 15 (factory L1
        # 80% set overall, 1% on integrated chains; L2/L4/L5 0) and the length word's bits 14-15
        # (factory L2 82,557/82,656)
        adj[i].append((twin, 0, side | ncls[i] << 8 | (adj[i][0][2] & 0xff), adj[i][0][3] & 0x8000,
                       adj[i][0][4] & 0xc000, 0, 0, None))
    extras = {}
    edge_regs.written = edge_regs.dropped = edge_regs.covered = 0
    if oneway_regs and dirs:
        for (nd, k), words in oneway_regulations(adj, real).items():
            extras[(nd, k)] = words
    for nd, fl, tl in regs or []:
        fi, ti = slot.get((nd, fl)), slot.get((nd, tl))
        if fi is None or ti is None or fi > 14 or ti > 14:
            edge_regs.dropped += 1; continue
        if not FMT.oneway_end_words and (adj[nd][ti][5] == 0x8000 or fi == ti and adj[nd][fi][5] == 0x4000):
            edge_regs.covered += 1; continue   # no traffic makes that turn: X08-02 writes no word for it
        w = regulation_word(fi)
        lst = extras.setdefault((nd, ti), [])
        if w in lst or regulation_word(ALL_ENTRIES) in lst:
            edge_regs.covered += 1; continue   # already prohibited
        if len(lst) >= 14:          # w5 bits 6-13 hold the count; 14 is as far as this was tested
            edge_regs.dropped += 1; continue
        lst.append(w); edge_regs.written += 1
    body = []
    for old in order:
        x, y = nodes[old]; ents = adj[old]
        if not ents: continue
        oc = ncls[old]
        assert oc is not None    # an entry means a link ends here, and node_classes gave that node its class
        # the entry count shares its word with x, so 15 is the ceiling; above it x is corrupted
        assert len(ents) <= 15, 'node %r has %d entries, too many for the count nibble' % (nodes[old], len(ents))
        flag = node_flags[old] if node_flags else END_FLAG if l2_twin and l2_twin[old] else 0
        body += [(len(ents) << 12) | x, oc << 12 | y, flag]
        for k, (other, lid, cls, a, length, ow, w4, _) in enumerate(ents):
            ex = regulation_order(extras.get((old, k), ()), k)
            body += [other, w4, ow | len(ex) << 6, lid, cls, a, length] + ex
    live = [old for old in order if adj[old]]
    nn = len(live)
    ends = [[e[2] & 0xf for e in adj[old][:real[old]]] for old in live] if FMT.ends_by_link else None
    unit = unit_head([ncls[old] for old in live], [real[old] for old in live], ends) + body
    out, hdr = record_head(level, y0, x0, row, col, [(0x1b, len(unit))], country)
    out += struct.pack('>%dH' % len(unit), *unit)
    if level == 1:
        return out, FMT.deflate(out)
    if level in (4, 5): return out, None
    # own index in record order is the key other blocks' triples address this node by; it stays
    # fixed even though the stream below is written in a different order (sorted by cell word)
    pos_of = {old: k for k, old in enumerate(live)}
    pairs = {}
    for old in pos_of:
        pair = l1_pair[old] if l1_pair else None
        if pair:
            pairs[old] = pair
        else:
            # no L1 twin: still give the node its own border cell, from its own x,y,
            # so the border-mode guard at 0x354830 sees it (TRACE058 Q3)
            x, y = nodes[old]
            pairs[old] = ((y * 4 // 2048) << 14 | (x * 4 // 2048) << 6, pos_of[old])
    cellof = {old: pairs[old][0] for old in pos_of}
    # a cell's nodes by child node in both formats: 2,948 of 2,948 records of QY7 B58R050R, 2,005 of 2,005 of QY8 B48R060R
    stream_order = sorted(pos_of, key=lambda old: (cellof[old], pairs[old][1], pos_of[old]))
    pb = [nn, 0xa100]   # part b: connection table
    for old in stream_order:
        cw, child = pairs[old]
        pb += [len(adj[old]) << 12, pos_of[old], cw, child]
        for other, lid, cls, a, length, _, _, nxt in adj[old]:
            if cls & 0x8000:
                # factory: the far node's own L1 child (31,826/31,826 on four QY7 tiles, 5,324/5,324 on four QY8)
                tc = edge_child.get(old)
                assert tc is not None or not l1_pair, 'edge node %d has no level-1 child across the line' % pos_of[old]
                pb += [other, mirror_cell(cw, cls & 0xe000), other if tc is None else tc]
            else:
                # factory: w4 is the L1 node next along the link from the twin (36,326/36,326 on B30R070R)
                assert nxt is not None or not l1_next, 'node %d has a link with no level-1 node next along it' % pos_of[old]
                # a (cell, node) pair is the twin across a level-1 parcel line, in that parcel (Format.next_across)
                pb += [other, *nxt] if isinstance(nxt, tuple) else [other, cw, other if nxt is None else nxt]
    pb += [hdr[0], hdr[1]]
    partb, _ = record_head(level, y0, x0, row, col, [(0xffffffff, 0), (0x1b, len(pb))], country)
    partb += struct.pack('>%dH' % len(pb), *pb)
    return out, partb

def make_dir(level, y0, x0, recs, fmt=clarion_format.DEFAULT) -> clarion_tile.Dir:
    """Section-2 directory: one pair per column, 32 slots of parcel rows. X08-03 writes kind
    0x1046 at both levels; X08-02 level 2 has 512-byte slots, two pairs to a column."""
    typ = dict(fmt.levels[2])[level]
    body = clarion_format.slot_body(2, typ); npairs = body // 8
    x0 -= fmt.x_base
    slots: dict[int, clarion_tile.Slot] = {}
    for row, cols in sorted(recs.items()):
        pairs = [b'\xff' * 8] * npairs; rlist: list[clarion_tile.Rec] = []
        for col, (plain, comp) in sorted(cols.items()):
            if level == 1:
                pairs[col] = struct.pack('>II', len(comp) // 2, len(plain) // 2)
                rlist.append(clarion_tile.Rec(k=col, raw=comp, words=len(plain) // 2))
            elif fmt is not clarion_format.X08_03:
                # X08-02: the two parts are zlib records of their own, in pairs 2c and 2c+1
                for k, part in ((2 * col, plain), (2 * col + 1, comp)):
                    z = fmt.deflate(part)
                    pairs[k] = struct.pack('>II', len(z) // 2, len(part) // 2)
                    rlist.append(clarion_tile.Rec(k=k, raw=z, words=len(part) // 2))
            else:
                pairs[col] = struct.pack('>II', len(plain) // 2, len(comp) // 2)
                rlist.append(clarion_tile.Rec(k=col, raw=plain + comp, words=len(comp) // 2))
        slots[row] = clarion_tile.Slot(body=b''.join(pairs), recs=rlist)
    n = {1: 1, 2: 4}[level]
    return clarion_tile.Dir(kind=(12 + 32 * (4 + body)) // 2, ab=(32, 32), y=y0, x=x0 & 0xffff, typ=typ, body=body, nslots=32,
                            slots=slots, empty_bodies={i: b'\xff' * body for i in range(32) if i not in slots},
                            box=(y0 + n, y0, x0 & 0xffff, (x0 + n) & 0xffff))
