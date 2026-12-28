#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the level-4 and level-5 routing graphs in LEV3456R.DAT from the level-2 road graph."""
import collections
import os
import struct
from dataclasses import dataclass, field
from typing import Collection, Literal, Sequence, TypedDict

import clarion_bg
import clarion_format
import clarion_rd
import clarion_tile
import fa_encode
import lev_file
import lev_roads
import rd_build
import rd_encode
from tile_scan import TileScan

Parcel = tuple[int, int]
LinkShape = lev_roads.LinkShape
Gid = tuple[str, int, int] | tuple[Parcel, int]
Geo = tuple[float, float]


class Link(TypedDict):
    a: Gid
    b: Gid
    length: float
    cls: int
    speed: float
    direction: int
    w4: int
    parcel: Parcel
    child: tuple[Parcel, int]
    next_a: Gid
    next_b: Gid
    pa: Parcel
    pb: Parcel
    path: list[Geo]
    ref: str | None
    members: list[tuple[Parcel, int, int]]
    shape: tuple[Parcel, int] | None
    up: frozenset[int]


class Layer2(TypedDict):
    nodes: dict[Gid, list[tuple[Parcel, int]]]
    links: list[Link]
    level: Literal[2]
    records: dict[Parcel, clarion_rd.RdRecord]
    paths: list[str]


class LayerUp(TypedDict):
    nodes: dict[Gid, list[tuple[Parcel, int]]]
    links: list[Link]
    level: Literal[4, 5]
    geo: dict[Gid, Geo]


Layer = Layer2 | LayerUp


class LevelRec(TypedDict):
    gids: list[Gid]
    pos: dict[Gid, int]
    links: list[Link]
    nodes: list[tuple[int, int]]
    refpc: list[tuple[Parcel, int]]
    refs: list[tuple[int, int]]
    # set by encode_level
    a: bytes
    b: bytes
    edges: dict[int, tuple[int, int]]
    ids: list[int]


@dataclass
class GraphStats:
    counts: dict[int, tuple[int, int, int]]
    l2_patched: bool
    shapes: dict[int, dict[Parcel, list[LinkShape]]]
    l2_flags: collections.Counter[int]
    coarse_words: collections.Counter[str] = field(default_factory=collections.Counter)


def part_a(raw):
    units = [struct.unpack_from('>II', raw, 12 + 8 * i) for i in range(5)]
    return raw[:2 * max(o + n for o, n in units if o != 0xffffffff)]




def two_records(fmt, level=2):
    """Whether a graph record's two parts are zlib records of their own, in the pairs 2c and
    2c + 1 of a column. X08-02 has them so at levels 2, 4 and 5; X08-03 ships one raw record."""
    return clarion_format.slot_body(2, dict(fmt.levels[2])[level]) == 512


def l2_geo(pc: Parcel, x: int, y: int) -> Geo:
    return pc[1] / 8 - 924 + x / 16384, pc[0] / 12 + y / 24576


def l2_drawn(tile) -> dict[tuple[Parcel, int, int], tuple[list[Geo], str | None, tuple[Parcel, int], frozenset[int]]]:
    """{(parcel, class, link id): (points, route number, shape, coarse levels)} of a tile's
    level-2 road shapes, the points as (lon, lat) in drawn order, the shape as (parcel, word
    offset) and the levels as the upper-link words rd_build left in its header."""
    shapes: dict[Parcel, bytes] = {}; names: dict[Parcel, bytes] = {}; out = {}
    for r in tile.records(section=1, level=2):
        pl = r.plain()
        if len(pl) < 44: continue
        w = struct.unpack_from('>22H', pl)
        if w[2] == 0x00fa and w[7] != 0xffff: shapes[w[0], w[1]] = pl   # a QY7 background is 0x00fa too, with no layer table
        elif w[11] != 0xffff: names[w[0], w[1]] = pl[4 * w[11]:4 * (w[11] + w[12])]
    for code, pl in shapes.items():
        pc = clarion_bg.parcel_rowcol(2, *code)
        w = struct.unpack('>%dH' % (len(pl) // 2), pl)
        sec = names.get(code)
        for S in fa_encode.parse_record(pl, 2)[2]:
            ref = None
            if sec and S['name'] != 0xffff:
                o = 2 * S['name']; n = struct.unpack_from('>H', sec, o + 8)[0]
                text = sec[o + 10:o + 10 + n].rstrip(b'\0').decode(tile.fmt.codec, 'replace')
                ref = dict(part.split('=', 1) for part in text.split(';') if '=' in part).get('2')
            q = S['at'] + 6 + (w[S['at'] + 3] & 3)
            up = frozenset(lv for u in w[q:q + (w[S['at']] >> 13)] for lv in (4, 5) if u & 0xe000 == fa_encode.UPPER_LEVEL[lv])
            run: list[Geo] = []
            for at, (kind, lid) in sorted(S['points'].items()):
                run.append(l2_geo(pc, w[at] & 0x7ff, w[at + 1] & 0x7ff))
                if kind == 'end':
                    out[pc, S['cls'], lid & 0x1fff] = (run, ref, (pc, S['at']), up); run = run[-1:]
    return out


def emitted_l2_layer(paths: Sequence[str]) -> Layer2:
    """Read the exact L2 nodes, indexes and link metadata emitted in the road tiles."""
    records: dict[Parcel, clarion_rd.RdRecord] = {}; drawn = {}
    for path in paths:
        with TileScan(path) as tile:
            drawn.update(l2_drawn(tile))
            two = two_records(tile.fmt)
            for rr in tile.records(section=2, level=2):
                if two and rr.k % 2: continue   # part B
                rec = clarion_rd.parse_record(part_a(rr.plain()))
                pc = clarion_bg.parcel_rowcol(2, *rec['code'])
                assert pc not in records, 'duplicate L2 parcel %r in %s' % (pc, path)
                records[pc] = rec
    nodes: collections.defaultdict[Gid, list[tuple[Parcel, int]]] = collections.defaultdict(list); links: list[Link] = []
    for pc, rec in sorted(records.items()):
        gids: dict[int, Gid] = {}
        for i, nd in enumerate(rec['nodes']):
            sides = {e['cls'] & 0xe000 for e in nd['entries'] if e['cls'] & 0x8000}
            if sides:
                # both copies of a parcel-line node share one id: the copy at 2047 is the
                # neighbour's copy at 0, one unit further on
                x = 2048 if 0xa000 in sides and nd['x'] == 2047 else nd['x']
                y = 2048 if 0x8000 in sides and nd['y'] == 2047 else nd['y']
                gid = ('edge', pc[1] * 2048 + x, pc[0] * 2048 + y)
            else:
                gid = (pc, i)
            gids[i] = gid; nodes[gid].append((pc, i))
        ends = collections.defaultdict(list)
        for i, nd in enumerate(rec['nodes']):
            for e in nd['entries']:
                if not e['cls'] & 0x8000:
                    ends[e['cls'] & 0xf, e['id'] & 0x1fff].append((i, e))
        for (cls, lid), pair in sorted(ends.items()):
            assert len(pair) == 2, (pc, cls, lid, len(pair))
            (i, ei), (j, ej) = pair
            if ei['id'] & 0x2000: (i, ei), (j, ej) = (j, ej), (i, ei)   # a link runs from the end without the flag
            # bits 14-15 of a level-2 length word are the factory's per-link code, not multiplier bits
            length = (rd_encode.unscaled(ei['b']) + rd_encode.unscaled(ej['b'])) / 2
            tenths = (rd_encode.unscaled(ei['a'], rd_encode.TIME_UNITS) + rd_encode.unscaled(ej['a'], rd_encode.TIME_UNITS)) / 2
            speed = length / (tenths / 10) * 3.6
            bits = ei['w5'] & 0xc000, ej['w5'] & 0xc000
            direction = 1 if bits == (0x4000, 0x8000) else -1 if bits == (0x8000, 0x4000) else 0
            assert ei['w4'] == ej['w4'], (pc, cls, lid, ei['w4'], ej['w4'])
            pts = [l2_geo(pc, rec['nodes'][k]['x'], rec['nodes'][k]['y']) for k in (i, j)]
            path, ref, shape, up = drawn.get((pc, cls, lid), (pts, None, None, frozenset()))
            if path[0] != pts[0] and path[-1] == pts[0]: path = path[::-1]
            links.append(Link(a=gids[i], b=gids[j], length=length, cls=cls, speed=speed,
                              direction=direction, w4=ei['w4'], parcel=pc, child=(pc, lid),
                              next_a=gids[j], next_b=gids[i], pa=pc, pb=pc, path=path, ref=ref,
                              members=[(pc, cls, lid)], shape=shape, up=up))
    return Layer2(nodes=nodes, links=links, level=2, records=records, paths=list(paths))


def parent_of(level: int, parcel: Parcel) -> Parcel:
    """The level-4 or level-5 parcel containing one child parcel."""
    if level == 4:
        row, col = parcel
        return (row - rd_build.ORIGIN[0] * 8) // 16, (col - rd_build.ORIGIN[1] * 8) // 16
    return parcel[0] // 4, parcel[1] // 4


def child_word(level: int, parcel: Parcel) -> int:
    """The child parcel's address inside its parent, measured from factory part B."""
    if level == 4:
        row, col = parcel
        r = (row - rd_build.ORIGIN[0] * 8) % 16
        c = (col - rd_build.ORIGIN[1] * 8) % 16
        return r << 12 | c << 4
    return parcel[0] % 4 << 14 | parcel[1] % 4 << 6


def child_node_ref(child: Layer, gid: Gid, parent: Parcel, level: int) -> tuple[Parcel, int]:
    choices = [(pc, i) for pc, i in child['nodes'][gid] if parent_of(level, pc) == parent]
    assert choices, (level, parent, gid, child['nodes'][gid])
    return sorted(choices)[0]


def quant(level: int, parent: Parcel, geo: Sequence[float], origin: Parcel,
          sides: Collection[tuple[int, int]] | None = None) -> tuple[int, int]:
    """Position in the parcel. Shape points use 0..2047; a node is clamped to 1..2046 except on the
    sides where a neighbour parcel uses it, the factory's parcel-line nodes (sides = SIDE keys)."""
    lon0, lat0, w, h = clarion_bg.parcel_geo(level, origin[0], origin[1], *parent)
    x, y = round((geo[0] - lon0) / w * 2048), round((geo[1] - lat0) / h * 2048)
    if sides is None:
        return max(0, min(2047, x)), max(0, min(2047, y))
    return (max(0 if (-1, 0) in sides else 1, min(2047 if (1, 0) in sides else 2046, x)),
            max(0 if (0, -1) in sides else 1, min(2047 if (0, 1) in sides else 2046, y)))


def geo_of(child: Layer, gid: Gid) -> Geo:
    pc, i = child['nodes'][gid][0]
    if child['level'] == 2:
        nd = child['records'][pc]['nodes'][i]
        return l2_geo(pc, nd['x'], nd['y'])
    return child['geo'][gid]


def marker(level, row, col):
    """The five rotating child-grid selectors used by factory level-4 and level-5 part B. They
    follow absolute position: calibrated at origin (32, 896), a shift of the origin moves k."""
    oy, ox = rd_build.ORIGIN
    if level == 4:
        k = row - col + ((oy - ox) - (32 - 896)) // 2
    else:
        k = col - row + ((ox - oy) - (896 - 32)) // 8
    return 0x2100 + 0x2000 * (k % 5)


def encodable(length_m, kmh):
    """Whether one link's length and travel time fit their words; a sparse network can
    otherwise merge a chain past the longest one (82 km)."""
    try:
        rd_encode.cost_words(length_m, kmh)
    except ValueError:
        return False
    return True


def collapse(per: dict[Parcel, list[Link]], level: int = 5) -> None:
    """Collapse compatible degree-two child nodes without crossing a target-parcel boundary.
    The links of one level-2 shape join first, so a shape is never left over two links: its
    header names one (fill_coarse_words). Level 4 then joins two shapes only across a level-2
    parcel line and keeps the node where a shape ends inside a parcel, as the factory does: no
    level-4 node sits inside a level-2 shape (0 of 20,873 on QY7, 0 of 27,272 on QY8), and a
    shape end with nothing else differing keeps its node on 49% and 64%. Level 5 joins all it
    can; the factory keeps 8% and 36% there. No join leaves two links between one pair of
    nodes: the unit finds a link by its far node and takes the first entry that leads there
    (Navi.exe 0x339af4), so the second link of a pair is never read. The stock QY8 card has no
    such pair in 1,398,594 level-4 and 194,588 level-5 link ends."""
    owners = collections.defaultdict(set)
    for parent, links in per.items():
        for link in links:
            owners[link['a']].add(parent); owners[link['b']].add(parent)
    for parent, shapes in ((parent, shapes) for shapes in (True, False) for parent in per):
        links = per[parent]
        changed = True
        while changed:
            changed = False; inc = collections.defaultdict(list)
            joined = {frozenset((link['a'], link['b'])) for link in links}
            for k, link in enumerate(links):
                inc[link['a']].append(k); inc[link['b']].append(k)
            for node, at in inc.items():
                if len(at) != 2 or len(owners[node]) != 1: continue
                p, q = at; a, b = links[p], links[q]
                if a['cls'] != b['cls'] or a.get('up') != b.get('up'): continue
                # a one-way link and a two-way one stay apart, as rd_build.coarse_runs takes them to
                if bool(a['direction']) != bool(b['direction']): continue
                # nor two link codes: a factory level-4 link and its end level-2 links share one, 24,373 of 24,373
                if a.get('w4', 0) >> 12 != b.get('w4', 0) >> 12: continue
                if shapes and (a.get('shape') is None or a.get('shape') != b.get('shape')): continue
                if not shapes and level == 4 and node[0] != 'edge': continue
                # only two links that run the same way join: the shapes under the merged link
                # all run its way then, as the unit takes them to (Navi.exe 0x3605a0)
                if (a['b'] == node) != (b['a'] == node): continue
                if a['b'] != node: a, b = b, a
                x, y = a['a'], b['b']
                if x == y or frozenset((x, y)) in joined: continue
                def allows(link, u, v):
                    return (link['direction'] == 0 or
                            link['direction'] > 0 and (link['a'], link['b']) == (u, v) or
                            link['direction'] < 0 and (link['b'], link['a']) == (u, v))
                fwd = allows(a, x, node) and allows(b, node, y)
                back = allows(b, y, node) and allows(a, node, x)
                if not fwd and not back: continue
                length = a['length'] + b['length']
                speed = length / (a['length'] / a['speed'] + b['length'] / b['speed'])
                if not encodable(length, speed): continue
                pa, pb = a.get('path', []), b.get('path', [])
                merged = Link(a=x, b=y, length=length, cls=a['cls'], speed=speed,
                              members=a.get('members', []) + b.get('members', []),
                              shape=a.get('shape') if shapes else None,
                              path=pa + pb[1:], ref=(a if a['length'] >= b['length'] else b).get('ref'),
                              direction=0 if fwd and back else 1 if fwd else -1,
                              w4=a.get('w4', 0), parcel=a['parcel'], child=a['child'], up=a.get('up', frozenset()),
                              next_a=a['next_a' if a['a'] == x else 'next_b'],
                              pa=a['pa' if a['a'] == x else 'pb'],
                              next_b=b['next_b' if b['b'] == y else 'next_a'],
                              pb=b['pb' if b['b'] == y else 'pa'])
                links[:] = [link for k, link in enumerate(links) if k not in (p, q)] + [merged]
                changed = True; break


EDGE_STEP = {0x8000: (1, 0), 0xa000: (0, 1), 0xc000: (-1, 0), 0xe000: (0, -1)}   # row and column step of an edge entry's side
NO_NODE = 0x3fff      # the far index of an edge entry into a parcel the file lacks (factory: 9 on level 4)


def seal_seams(levels: dict[int, lev_file.LevDir], rebuilt: dict[int, set[Parcel]], cut: dict[int, set[Parcel]],
               fmt=clarion_format.DEFAULT) -> collections.Counter[str]:
    """Edge entries of the kept factory parcels that lead into a parcel we cut and rebuilt, or cut
    and dropped, name a node that is not there any more. Give them the factory's far index for a
    missing parcel, in part A and in the part B triple, so the stock side ends at our border."""
    st: collections.Counter[str] = collections.Counter()
    for level, D in levels.items():
        two = two_records(fmt, level)
        for row, recs in enumerate(D['rows']):
            if not recs: continue
            for col in range(len(recs) // (2 if two else 1)):
                if (row, col) in cut[level] or (row, col) in rebuilt[level]: continue
                ra, rb = recs[2 * col] if two else recs[col], recs[2 * col + 1] if two else None
                if ra is None or (two and rb is None): continue
                a_raw, b_raw = (lev_file.plain_of(ra), lev_file.plain_of(rb)) if rb is not None else lev_file.raw_of(ra)
                pa, pb = clarion_rd.parse_record(a_raw), clarion_rd.parse_part_b(b_raw)
                at = {n['upper']: n for n in pb['nodes']}
                hit = 0
                for i, node in enumerate(pa['nodes']):
                    for k, e in enumerate(node['entries']):
                        step = EDGE_STEP.get(e['cls'] & 0xe000) if e['cls'] & 0x8000 else None
                        if step is None or (row + step[0], col + step[1]) not in cut[level] or e['other'] & NO_NODE == NO_NODE: continue
                        e['other'] |= NO_NODE
                        t = at[i]['entries']
                        t[k] = (NO_NODE,) + tuple(t[k][1:])
                        hit += 1
                if not hit: continue
                a, b = clarion_rd.encode_record(pa), clarion_rd.encode_part_b(pb)
                if two: recs[2 * col], recs[2 * col + 1] = lev_file.zrec(a), lev_file.zrec(b)
                else: recs[col] = lev_file.rawrec(a, b)
                st['L%d records' % level] += 1; st['L%d entries' % level] += hit
    return st


def pairing_record(level, origin, parent, country, code, ordered, refs, adjacency):
    """Factory-form part B: a block per upper node, sorted by child parcel, then by upper
    node in X08-03 and by child node in X08-02."""
    blocks = []
    for upper in range(len(ordered)):
        parcel, child = refs[upper]
        blocks.append((parcel, upper, child, adjacency[upper]))
    unit = [len(blocks), marker(level, *parent)]
    by_child = rd_build.FMT.pairing_by_child
    for parcel, upper, child, entries in sorted(blocks, key=lambda b: (b[0], b[2] if by_child else b[1], b[1])):
        unit += [len(entries) << 12, upper, parcel, child]
        for e in entries: unit += e
    unit += [code[0], code[1]]
    head, _ = rd_encode.record_head(level, origin[0], origin[1], parent[0], parent[1],
                                    [(0xffffffff, 0), (0x1b, len(unit))], country)
    return head + struct.pack('>%dH' % len(unit), *unit)


SIDE = {(-1, 0): 0xe000, (1, 0): 0xa000, (0, -1): 0xc000, (0, 1): 0x8000}


def next_ref(child, level, own, gid, next_gid, first_pc):
    """A link triple's child reference: the next child node along the link in the node's own
    child parcel, or, when the link leaves through the node's other copy across a child-parcel
    line, that copy itself. Factory L4 and L5 link triples all fit this (coarse064)."""
    own_pc, _ = own
    if first_pc == own_pc:
        copies = [k for pc, k in child['nodes'][next_gid] if pc == own_pc]
    else:
        copies = [k for pc, k in child['nodes'][gid] if pc == first_pc]
    assert copies, (level, own, gid, next_gid, first_pc)
    return child_word(level, first_pc), min(copies)


def length_top(level, up):
    """Bits 14-15 of a coarse link's length word, the road's rank: 0 where level 5 has the
    link, 1 on a level-4 link that level 5 has not. The unit weights a link's cost by it
    (Navi.exe 0x32cf94). Factory level 4: 719,740 link ends carry 1 against 721,376 with no
    level above on QY7; every level-5 end carries 0."""
    return 1 if level == 4 and 5 not in up else 0


Countries = dict[tuple[int, Parcel], list[int]]


def encode_level(child: Layer, records: dict[Parcel, LevelRec], level: int, origin: Parcel, country: int,
                 occurrences: dict[Gid, list[tuple[Parcel, int]]], hierarchy: set[Gid] | None = None,
                 listed: Countries | None = None) -> None:
    """Encode prepared records after the next level's hierarchy membership is known.
    listed: {(level, parcel): countries} for the records that name more than the profile's."""
    hierarchy = hierarchy or set()
    for parent, R in records.items():
        here = (listed or {}).get((level, parent)) or country
        nodes = R['nodes']
        links = [(R['pos'][l['a']], R['pos'][l['b']], l['length']) for l in R['links']]
        classes = [l['cls'] for l in R['links']]; speeds = [l['speed'] for l in R['links']]
        dirs = [l['direction'] for l in R['links']]
        # bits 1-2 count the levels above that have the link: level 5 for a level-4 link of its classes
        w4 = [l.get('w4', 0) & ~0x6 | (0x2 if level == 4 and 5 in l['up'] else 0) for l in R['links']]
        counts = collections.Counter(); ids = []
        for cls in classes:
            counts[cls] += 1; ids.append(counts[cls])
        edges: dict[int, tuple[int, int]] = {}; edge_far: dict[int, tuple[Parcel, int]] = {}
        for i, gid in enumerate(R['gids']):
            for far_parent, far_i in occurrences[gid]:
                delta = far_parent[1] - parent[1], far_parent[0] - parent[0]
                if delta in SIDE:
                    edges[i] = (SIDE[delta], far_i); edge_far[i] = (far_parent, far_i); break
        # one of two nodes either side of a line inside a level-5 parcel has the block, so the flag (factory: 618 of 618)
        flags = [0x2000 if gid in hierarchy and (parent, i) == min(o for o in occurrences[gid] if parent_of(5, o[0]) == parent_of(5, parent))
                 else 0 for i, gid in enumerate(R['gids'])]
        a, _ = rd_encode.build_record_edges(level, origin[0], origin[1], parent[0], parent[1],
                                            nodes, links, edges, compress=False, class_codes=classes,
                                            speeds=speeds, country=here, dirs=dirs, ids=ids,
                                            node_flags=flags, link_w4=w4,
                                            tops=[length_top(level, l['up']) for l in R['links']])
        refs = R['refs']
        adjacency = [[] for _ in nodes]
        for l in R['links']:
            i, j = R['pos'][l['a']], R['pos'][l['b']]
            adjacency[i].append((j,) + next_ref(child, level, R['refpc'][i], l['a'], l['next_a'], l['pa']))
            adjacency[j].append((i,) + next_ref(child, level, R['refpc'][j], l['b'], l['next_b'], l['pb']))
        for i, (far_parent, far_i) in edge_far.items():
            far_ref = records[far_parent]['refs'][far_i]
            adjacency[i].append((far_i, far_ref[0], far_ref[1]))
        code = struct.unpack_from('>HH', a)
        b = pairing_record(level, origin, parent, here, code, R['gids'], refs, adjacency)
        pa = clarion_rd.parse_record(a); pb = clarion_rd.parse_part_b(b)
        assert clarion_rd.encode_record(pa) == a and clarion_rd.encode_part_b(pb) == b
        assert sorted(n['upper'] for n in pb['nodes']) == list(range(len(pa['nodes'])))
        # part B addresses part-A nodes by index, so the encoder must have kept our node order
        assert [(n['x'], n['y']) for n in pa['nodes']] == nodes, (level, parent)
        R.update(a=a, b=b, edges=edges, ids=ids)


def link_shapes(level: int, records: dict[Parcel, LevelRec], origin: Parcel,
                upper: dict[tuple[Parcel, int, int], dict[int, int]] | None = None) -> dict[Parcel, list[LinkShape]]:
    """{parcel: [(class, route number, points, link id, level-5 link id, direction, ring)]}, one
    item per graph link, for lev_roads.graph_build. The unit draws a route link from the
    section-1 shape that carries its class and id (Navi.exe 0x516604), so each link gets its
    own points, from its first node to the node whose entry carries the drawn-end flag;
    lev_roads.put chains them into shapes. A link has LINK_MAXPTS points at most; a longer run is simplified harder. upper is
    build()'s {level-2 link: {level: id}}, from which a level-4 shape names its level-5 link."""
    out: dict[Parcel, list[LinkShape]] = {}
    for parent, R in sorted(records.items()):
        items: list[LinkShape] = []
        for link, lid in zip(R['links'], R['ids']):
            start, end = R['nodes'][R['pos'][link['a']]], R['nodes'][R['pos'][link['b']]]
            path = [list(p) for p in link.get('path', ())]; tol = lev_roads.TOLERANCE[level]
            while True:
                mid = rd_build.simplify(path, tol)[1:-1] if len(path) > 2 else []
                pts = [start]
                for p in mid:
                    q = quant(level, parent, p, origin)
                    if q != pts[-1]: pts.append(q)
                if len(pts) > 1 and pts[-1] == end: pts.pop()
                pts.append(end)
                if len(pts) <= lev_roads.LINK_MAXPTS: break
                tol *= 1.25
            above = {upper.get(m, {}).get(5) for m in link.get('members', ())} if upper and level == 4 else set()
            items.append((link['cls'], link.get('ref'), pts, lid, above.pop() if len(above) == 1 else None, link['direction'],
                          link.get('w4', 0) & 0x7000 == 0x7000))
        out[parent] = items
    return out


def build_level(child: Layer, level: Literal[4, 5], origin: Parcel, country: int,
                listed: Countries | None = None) -> tuple[dict[Parcel, LevelRec], LayerUp, dict[Gid, list[tuple[Parcel, int]]]]:
    """Reparcel one child graph, retaining its topology and adding resolving down-pointers.
    A link goes in where its level-2 shape's header has a word for the level."""
    per: collections.defaultdict[Parcel, list[Link]] = collections.defaultdict(list)
    for link in child['links']:
        if level not in link['up']: continue
        per[parent_of(level, link['parcel'])].append(link.copy())
    collapse(per, level)
    users: collections.defaultdict[Gid, set[Parcel]] = collections.defaultdict(set)
    for parent, links in per.items():
        for link in links:
            users[link['a']].add(parent); users[link['b']].add(parent)
    occurrences: collections.defaultdict[Gid, list[tuple[Parcel, int]]] = collections.defaultdict(list); records: dict[Parcel, LevelRec] = {}
    for parent, links in sorted(per.items()):
        gids: list[Gid] = []
        for link in links:
            for gid in (link['a'], link['b']):
                if gid not in gids: gids.append(gid)
        ncls: dict[Gid, int] = {}
        for link in links:
            for gid in (link['a'], link['b']): ncls[gid] = min(ncls.get(gid, 15), link['cls'])
        sides = {gid: {(p[1] - parent[1], p[0] - parent[0]) for p in users[gid]} & SIDE.keys() for gid in gids}
        gids.sort(key=lambda gid: (ncls[gid], quant(level, parent, geo_of(child, gid), origin, sides[gid]), repr(gid)))
        pos = {gid: i for i, gid in enumerate(gids)}
        for gid in gids: occurrences[gid].append((parent, pos[gid]))
        nodes = [quant(level, parent, geo_of(child, gid), origin, sides[gid]) for gid in gids]
        refpc = [child_node_ref(child, gid, parent, level) for gid in gids]
        refs = [(child_word(level, pc), i) for pc, i in refpc]
        records[parent] = LevelRec(gids=gids, pos=pos, links=links, nodes=nodes, refpc=refpc, refs=refs,
                                   a=b'', b=b'', edges={}, ids=[])
    encode_level(child, records, level, origin, country, occurrences, listed=listed)
    geo = {gid: geo_of(child, gid) for gid in occurrences}
    layer_nodes: collections.defaultdict[Gid, list[tuple[Parcel, int]]] = collections.defaultdict(list)
    layer_links: list[Link] = []
    for parent, R in records.items():
        for gid, i in R['pos'].items(): layer_nodes[gid].append((parent, i))
        for link in R['links']:
            layer_links.append({**link, 'parcel': parent, 'child': (parent, 0), 'next_a': link['b'], 'next_b': link['a'],
                                'pa': parent, 'pb': parent})
    return records, LayerUp(nodes=layer_nodes, links=layer_links, level=level, geo=geo), occurrences


def directory(level: int, records: dict[Parcel, LevelRec], origin: Parcel, box: tuple[int, int, int, int], fmt=clarion_format.DEFAULT) -> lev_file.LevDir:
    side = {4: 2, 5: 8}[level]      # meshes a parcel; the box is 88 meshes a side in Europe, 120 in North America
    nrows, n = (box[0] - box[1]) // side, ((box[3] - box[2]) & 0xffff) // side
    two = two_records(fmt, level)
    rows = []
    npairs = 2 * n if two else n
    for row in range(nrows):
        recs: list[lev_file.LevRec | None] = [None] * npairs
        for col in range(n):
            if (row, col) in records:
                R = records[(row, col)]
                if two: recs[2 * col], recs[2 * col + 1] = lev_file.zrec(R['a']), lev_file.zrec(R['b'])
                else: recs[col] = lev_file.rawrec(R['a'], R['b'])
        rows.append(recs if any(recs) else None)
    return lev_file.LevDir(box=box, cols=n, y=origin[0], x=(origin[1] - 1024) & 0xffff,
                           typ=dict(fmt.levels[2])[level], pairs=npairs, rows=rows)


def patch_l2_flags(paths: Sequence[str], flags: dict[tuple[Parcel, int], int]) -> None:
    """Set hierarchy flags in emitted L2 records without changing tile layout or record sizes."""
    found = set()
    for path in paths:
        data = bytearray(open(path, 'rb').read())
        if two_records(clarion_format.of_header(data[:0x1000])):
            data = patch_l2_flags_zlib(bytes(data), flags, found)
        with TileScan(bytes(data)) as tile:
            for rr in tile.records(section=2, level=2) if tile.fmt.zmagic == clarion_format.X08_03.zmagic else ():
                rec = clarion_rd.parse_record(part_a(rr.plain()))
                pc = clarion_bg.parcel_rowcol(2, *rec['code'])
                u0 = rec['pairs'][0][0]
                for i, nd in enumerate(rec['nodes']):
                    flag = flags.get((pc, i), 0)
                    struct.pack_into('>H', data, rr.off + 2 * (u0 + nd['at'] + 2),
                                     nd['nflags'] & ~0x6000 | flag)
                    if flag: found.add((pc, i))
        tmp = path + '.hierarchy.tmp'
        with open(tmp, 'wb') as f: f.write(data)
        os.replace(tmp, path)
    assert found == set(flags), 'L2 hierarchy nodes absent from tiles: %r' % sorted(set(flags) - found)[:10]


def patch_l2_flags_zlib(data: bytes, flags: dict[tuple[Parcel, int], int], found: set[tuple[Parcel, int]]) -> bytearray:
    """The same for a tile whose level-2 graph records are compressed: part A is inflated,
    flagged and deflated again, and the tile is written back through clarion_tile, since a
    record's size may change. Only for a tile of our own; read_tile is banned on a factory one."""
    fmt = clarion_format.of_header(data[:0x1000])
    t = clarion_tile.read_tile(data)
    for sec in t['sections']:
        if sec['id'] != 2: continue
        for L in sec['levels']:
            if L['level'] != 2: continue
            for D in L['dirs']:
                for s in D['slots'].values():
                    body = bytearray(s['body'])
                    for r in s['recs']:
                        if r['k'] % 2: continue
                        plain = bytearray(fmt.inflate(r['raw']))
                        rec = clarion_rd.parse_record(bytes(plain))
                        pc = clarion_bg.parcel_rowcol(2, *rec['code'])
                        u0 = rec['pairs'][0][0]
                        for i, nd in enumerate(rec['nodes']):
                            flag = flags.get((pc, i), 0)
                            struct.pack_into('>H', plain, 2 * (u0 + nd['at'] + 2), nd['nflags'] & ~0x6000 | flag)
                            if flag: found.add((pc, i))
                        r['raw'] = fmt.deflate(bytes(plain))
                        struct.pack_into('>II', body, 8 * r['k'], len(r['raw']) // 2, len(plain) // 2)
                    s['body'] = bytes(body)
    return bytearray(clarion_tile.write_tile(t, clarion_tile.default_order(t)))


def l2_flag(fmt, in5: bool) -> int:
    """A level-2 node's hierarchy flag. QY8 counts the levels above that have the node:
    0x2000 for level 4 alone (34,725 nodes of factory B48R060R), 0x4000 with level 5 too
    (2,422). QY7 writes 0x2000 for either: 49,840 of 49,840 on its B48R060R."""
    return 0x4000 if in5 and fmt.level_count else 0x2000


def fill_record(plain: bytearray, level: int, upper: dict[tuple[Parcel, int, int], dict[int, int]], st: collections.Counter[str]) -> bool:
    """Write the level-4 and level-5 ids into one road-shape record's header words; True if any changed."""
    w = struct.unpack('>%dH' % (len(plain) // 2), plain)
    pc = clarion_bg.parcel_rowcol(level, w[0], w[1])
    pc2 = (pc[0] // 4, pc[1] // 4) if level == 1 else pc
    changed = False
    for S in fa_encode.parse_record(bytes(plain), level)[2]:
        q = S['at'] + 6 + (w[S['at'] + 3] & 3); words = w[q:q + (w[S['at']] >> 13)]
        if level == 1: lids = [u & 0x1fff for u in words if u & 0xe000 == fa_encode.UPPER_LEVEL[2]][:1]
        else: lids = [lid & 0x1fff for lid in S['links']]
        ids = [upper.get((pc2, S['cls'], lid), {}) for lid in lids]
        if any(i != ids[0] for i in ids): st['shapes over more than one coarse link'] += 1
        for k, u in enumerate(words):
            lv = {fa_encode.UPPER_LEVEL[4]: 4, fa_encode.UPPER_LEVEL[5]: 5}.get(u & 0xe000)
            if lv is None: continue
            if not ids or lv not in ids[0]: st['L%d words left empty' % lv] += 1; continue
            struct.pack_into('>H', plain, 2 * (q + k), u & 0xe000 | ids[0][lv])
            st['L%d words in level-%d shapes' % (lv, level)] += 1; changed = True
    return changed


def fill_coarse_words(paths: Sequence[str], upper: dict[tuple[Parcel, int, int], dict[int, int]]) -> collections.Counter[str]:
    """Write the coarse link ids into the header words rd_build --coarse-words left for them.
    upper: {(level-2 parcel, class, link id): {4: id, 5: id}}. A record keeps its size, so
    the shape index and the address references into it stay good. Only for a tile of our own."""
    st: collections.Counter[str] = collections.Counter()
    for path in paths:
        data = open(path, 'rb').read()
        fmt = clarion_format.of_header(data[:0x1000])
        t = clarion_tile.read_tile(data)
        for sec in t['sections']:
            if sec['id'] != 1: continue
            for L in sec['levels']:
                if L['level'] not in (1, 2): continue
                for D in L['dirs']:
                    for s in D['slots'].values():
                        body = bytearray(s['body'])
                        for r in s['recs']:
                            if r['k'] % 2: continue   # the background record
                            plain = bytearray(fmt.inflate(r['raw']))
                            if len(plain) < 44 or struct.unpack_from('>H', plain, 4)[0] != 0x00fa: continue
                            if not fill_record(plain, L['level'], upper, st): continue
                            r['raw'] = fmt.deflate(bytes(plain))
                            struct.pack_into('>II', body, 8 * r['k'], len(r['raw']) // 2, len(plain) // 2)
                        s['body'] = bytes(body)
        tmp = path + '.coarse.tmp'
        with open(tmp, 'wb') as f: f.write(clarion_tile.write_tile(t, clarion_tile.default_order(t)))
        os.replace(tmp, path)
    return st


def build(ways, profile, l2_tiles: Sequence[str], bbox=None,
          listed: Countries | None = None) -> tuple[dict[int, lev_file.LevDir], GraphStats]:
    """({4: directory, 5: directory}, GraphStats) for lev_build.

    listed is {(level, parcel): countries}: a record there names those, the rest the profile's.

    bbox=(lon0, lat0, lon1, lat1) keeps only the emitted L2 links with both ends inside
    it, for a minimal test graph, and skips patching hierarchy flags into the L2 tiles
    (those flags are not needed for a down-pointer to resolve, only, if at all, for the
    firmware to find the hierarchy from the fine side). Off by default; with no bbox this
    is the normal full graph, unchanged.
    """
    rd_build.use_profile(profile)
    if not l2_tiles: raise ValueError('coarse routing requires the emitted L2 road tiles')
    child = emitted_l2_layer(l2_tiles)
    if bbox is not None:
        lon0, lat0, lon1, lat1 = bbox
        def inside(gid):
            lon, lat = geo_of(child, gid)
            return lon0 <= lon <= lon1 and lat0 <= lat <= lat1
        child['links'] = [l for l in child['links'] if inside(l['a']) and inside(l['b'])]
    origin = profile.mesh_origin
    r4, layer4, occ4 = build_level(child, 4, origin, profile.country, listed)
    r5, layer5, _ = build_level(layer4, 5, origin, profile.country, listed)
    upper5 = set(layer5['nodes'])
    encode_level(child, r4, 4, origin, profile.country, occ4, upper5, listed)
    flags: dict[tuple[Parcel, int], int] = {}
    for parent, R in r4.items():
        for gid in R['gids']:
            pc, i = child_node_ref(child, gid, parent, 4)
            flags[pc, i] = l2_flag(profile.fmt, gid in upper5)
    upper: dict[tuple[Parcel, int, int], dict[int, int]] = collections.defaultdict(dict)
    for lv, recs in ((4, r4), (5, r5)):
        for R in recs.values():
            for link, lid in zip(R['links'], R['ids']):
                for m in link.get('members', ()): upper[m][lv] = lid
    words: collections.Counter[str] = collections.Counter()
    if bbox is None:
        words = fill_coarse_words(l2_tiles, upper)
        patch_l2_flags(l2_tiles, flags)
    fmt = profile.fmt
    my, mx = profile.coarse_meshes
    box = (origin[0] + my, origin[0], (origin[1] - fmt.x_base) & 0xffff, (origin[1] + mx - fmt.x_base) & 0xffff)
    dirs = {4: directory(4, r4, origin, box, fmt), 5: directory(5, r5, origin, box, fmt)}
    stats = GraphStats(
        counts={4: (len(r4), sum(len(r['nodes']) for r in r4.values()), sum(len(r['links']) for r in r4.values())),
                5: (len(r5), sum(len(r['nodes']) for r in r5.values()), sum(len(r['links']) for r in r5.values()))},
        l2_patched=bbox is None,
        shapes={4: link_shapes(4, r4, origin, upper), 5: link_shapes(5, r5, origin)},
        l2_flags=collections.Counter(flags.values()),
        coarse_words=words)
    return dirs, stats


def check(records: dict[Parcel, LevelRec], level: int) -> list[tuple[int, Parcel, str]]:
    """Round-trip both parts and verify every part-B node maps to its part-A node."""
    bad: list[tuple[int, Parcel, str]] = []
    for parent, R in records.items():
        a = clarion_rd.parse_record(R['a']); b = clarion_rd.parse_part_b(R['b'])
        if clarion_rd.encode_record(a) != R['a'] or clarion_rd.encode_part_b(b) != R['b']:
            bad.append((level, parent, 'round-trip'))
        if sorted(n['upper'] for n in b['nodes']) != list(range(len(a['nodes']))):
            bad.append((level, parent, 'pairing'))
    return bad
